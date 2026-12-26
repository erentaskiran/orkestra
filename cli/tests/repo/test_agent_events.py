#!/usr/bin/env python3
"""The contract of the live agent events without its reader: docs/events.md and the expected events in blood/tests/ belong together.
What ork-read makes of a session is tested in blood/tests/test_reader.py.
Run: python3 -I cli/tests/repo/test_agent_events.py -v"""
import glob
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness
from orkloop.guards import guards


DATA = os.path.join(harness.ROOT, "blood", "tests")
KINDS = {"hello", "end", "say", "call", "done", "test", "use", "plan", "gap", "sum", "unit"}
OF_ORK = [{"k": "unit", "u": "L1/u2", "t": 1767323045, "is": "start", "role": "green", "model": "opus"},
          {"k": "unit", "u": "L1/u2", "t": 1767323106, "is": "end", "role": "green", "outcome": "ok", "usd": 0.5},
          {"k": "test", "u": "L1/u4", "t": 1767323106, "by": "ork", "ran": 3, "bad": 1, "skip": 0, "names": ["t.a"]},
          {"k": "gap", "u": "L1/u2", "at": "L1/u2:10:-", "why": "skipped"},
          {"k": "end", "why": "done"}]
HEADING = "Keys of every event"
ROW = re.compile(r"^\| `([\w.\[\]]+)` \| (text|word|word or null|number|number or null|flag|list|object) \| (required|optional) \| *(\d*) *\|", re.M)
TYPES = {"text": str, "word": str, "word or null": (str, type(None)), "number": (int, float), "number or null": (int, float, type(None)), "flag": bool, "list": list, "object": dict}


def strings(value):
    if isinstance(value, (dict, list)):
        return [s for v in (value.values() if isinstance(value, dict) else value) for s in strings(v)]
    return [value] if isinstance(value, str) else []


def members(value, path=""):
    """(path, value) of everything in an event, such as ("items[].text", "Read"). An object in a list has only its members."""
    for key, v in value.items() if isinstance(value, dict) else (("[]", v) for v in value):
        at = path + key if key == "[]" or not path else f"{path}.{key}"
        if key != "[]" or not isinstance(v, dict):
            yield at, v
        if isinstance(v, (dict, list)):
            yield from members(v, at)


def read(*name):
    return harness.read_file(os.path.join(DATA, *name))


class AgentEvents(unittest.TestCase):
    def setUp(self):
        self.page = harness.read_file(os.path.join(harness.ROOT, "docs", "events.md"))
        self.rows = {name: {key: (type_, need, int(limit or 0)) for key, type_, need, limit in ROW.findall(body)}
                     for name, body in re.findall(r"^##+ `?([^`\n]+)`?\n(.*?)(?=^##|\Z)", self.page, re.M | re.S)}
        self.secrets = {name: "".join(parts) for name, parts in json.loads(read("secrets.json")).items()}
        self.expected = {os.path.basename(os.path.dirname(path)): [json.loads(x) for x in self.fill(harness.read_file(path)).splitlines()]
                         for path in glob.glob(os.path.join(DATA, "sessions", "*", "events.jsonl"))}
        self.assertTrue(self.expected, "no expected events in blood/tests/sessions")
        self.all = [e for events in self.expected.values() for e in events] + [json.loads(read("sum.json")), {"k": "end"}, *OF_ORK]

    def fill(self, text):
        return re.sub(r"\{\{x\*(\d+)\}\}", lambda m: "x" * int(m[1]), text)

    def misfits(self, event):
        """What event has that its table on the page does not allow."""
        kind = event.get("k")
        if kind not in KINDS:
            return [f"no kind {kind}"]
        rows = {**self.rows[HEADING], **self.rows[kind]}
        if kind in ("hello", "end", "sum"):
            rows = {**{key: rows[key] for key in (("k", "u") if kind == "sum" else ("k",))}, **self.rows[kind]}
        if kind == "unit" or kind == "test" and event.get("by") == "ork":
            rows = {key: row for key, row in rows.items() if key not in ("at", "id")}
        given = list(members(event))
        out = [f"{key} is missing" for key, (_, need, _) in rows.items() if need == "required" and key.isidentifier() and key not in event]
        for key, value in given:
            type_, _, limit = rows.get(key, (None, None, 0))
            if kind == "sum" and re.match(r"(n\.|(use|test|act)\[\])", key):
                continue
            if type_ is None or not isinstance(value, TYPES[type_]) or isinstance(value, bool) != (type_ == "flag"):
                out.append(f"{key} is {type(value).__name__}, the page says {type_}")
            elif type_ == "text" and len(value) > limit:
                out.append(f"{key} has {len(value)} letters, the limit is {limit}")
        return out

    def leaks(self, *texts):
        """The made-up secrets of which 8 letters in a row stand in one of texts."""
        return sorted(name for name, value in self.secrets.items() if any(value[i:i + 8] in text for i in range(len(value) - 7) for text in texts))

    def test_the_events_keep_to_the_page(self):
        self.assertEqual(KINDS - set(self.rows), set(), "kinds without a part on the page")
        self.assertEqual([(kind, key) for kind in (HEADING, *KINDS) for key, row in self.rows[kind].items() if row[0] == "text" and not row[2]], [], "texts without a limit")
        self.assertEqual([(e, why) for e in self.all for why in self.misfits(e)], [])
        self.assertEqual({e["k"] for e in self.all}, KINDS, "kinds without an expected event")
        used = {(e["k"], key) for e in self.all for key, _ in members(e)}
        self.assertEqual([(kind, key) for kind in KINDS for key in self.rows[kind] if (kind, key) not in used], [], "keys on the page that no expected event has")

    def test_an_event_that_does_not_fit_is_found(self):
        say = {"k": "say", "u": "u", "at": "u:1:-", "t": None, "text": "a"}
        self.assertEqual(self.misfits(say), [])
        for wrong in ({"text": "a" * 4001}, {"text": 1}, {"left": True}, {"prompt": "a"}, {"k": "word"}, {"at": None}):
            with self.subTest(wrong):
                self.assertNotEqual(self.misfits({**say, **wrong}), [])
        self.assertNotEqual(self.misfits({k: v for k, v in say.items() if k != "text"}), [])

    def test_no_event_holds_a_secret_or_a_prompt(self):
        self.assertEqual([label for label, rx in guards.SECRET_PATTERNS if not any(rx.search(v) for v in self.secrets.values())], [], "forms of tokens that ork knows and no secret has")
        for case, events in self.expected.items():
            with self.subTest(case):
                self.assertEqual(self.leaks(*strings(events)), [])
        known = [c["want"] for c in json.loads(read("texts.json"))["cases"] if "limit" not in c]
        self.assertEqual([t for t in known if self.leaks(t)], [])
        prompts = [t for case in self.expected for line in read("sessions", case, "session.jsonl").splitlines() for t in self.prompts(line)]
        self.assertGreater(len(prompts), 3)
        shown = "\n".join(strings(self.all))
        self.assertEqual([p for p in prompts if len(p) >= 12 and p[:12] in shown], [])

    def prompts(self, line):
        try:
            entry = json.loads(line)
        except ValueError:
            return
        message = entry.get("message") if isinstance(entry, dict) else None
        if not isinstance(message, dict):
            message = entry if isinstance(entry, dict) else {}
        content = message.get("content")
        for block in content if isinstance(content, list) else []:
            text = block.get("input", {}).get("prompt") if entry.get("type") == "assistant" else block.get("text")
            if text:
                yield text
        if isinstance(content, str):
            yield content

    def test_a_secret_in_an_event_is_found(self):
        for name, value in self.secrets.items():
            half = len(value) // 2
            for piece in (value, value[:half], value[half:]):
                with self.subTest(secret=name, piece=piece):
                    events = [*self.expected["closed"], {"k": "say", "text": f"it is {piece}."}]
                    self.assertIn(name, self.leaks(*strings(events)))

    def test_the_page_names_each_known_limit(self):
        limits = {c["limit"] for c in json.loads(read("texts.json"))["cases"] if "limit" in c} | set(json.loads(read("commands.json"))["limits"])
        self.assertTrue(limits)
        self.assertEqual([x for x in limits if x not in self.page.split("## Known limits")[1]], [])

    def test_no_home_folder_of_a_real_person(self):
        paths = [path for top in ("blood", "docs") for path in glob.glob(os.path.join(harness.ROOT, top, "**", "*"), recursive=True)
                 if os.path.isfile(path) and re.search(r"/blood/(tests|reader|painter|join/(src|tests))/|/blood/[^/]+$|/docs/events\.md$", path) and not path.endswith(".pyc")]
        self.assertGreater(len(paths), 30)
        for path in paths:
            with self.subTest(os.path.relpath(path, harness.ROOT)), open(path, encoding="utf-8", errors="replace") as f:
                self.assertEqual(set(re.findall(r"(?:/home|/Users|[Uu]sers\\+)/?([\w.-]+)", f.read())) - {"a", "anna", "bob"}, set())

    def test_ork_commits_the_test_data(self):
        for path in glob.glob(os.path.join(DATA, "**", "*.json*"), recursive=True):
            with self.subTest(os.path.relpath(path, DATA)):
                self.assertEqual(guards.secret_hits("+" + harness.read_file(path).replace("\n", "\n+"), []), [])


if __name__ == "__main__":
    unittest.main()
