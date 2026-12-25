#!/usr/bin/env python3
"""docs/events.md says what the reader does: each limit, each reason of a gap, the longest line and the number of the format.
Run: ORK_READ=<program> python3 -I blood/tests/test_page.py -v

The tables are read from the page and tried on the reader, so a number that changes on one side only is found."""
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_reader import Reader, answer, call, line, opened, read, said

PAGE = read("../../docs/events.md")
PARTS = dict(re.findall(r"^### `?([^`\n]+)`?\n(.*?)(?=^##|\Z)", PAGE, re.M | re.S))
LONG = "word " * 5000
FIXED = {("call", "id"): "the end of an id", ("call", "do"): "a word of the reader", ("done", "id"): "the end of an id", ("done", "do"): "a word of the reader",
         ("test", "id"): "the end of an id", ("test", "by"): "a word of the reader", ("gap", "why"): "a word of the reader", ("hello", "reader"): "the version"}


def limits():
    return {(kind, key): int(limit) for kind, body in PARTS.items() for key, limit in re.findall(r"^\| `([\w.\[\]]+)` \| text \| \w+ \| (\d+) \|", body, re.M)}


def number(text):
    return int(re.sub(r"\D", "", text))


class Page(Reader):
    def one(self, kind, *lines):
        got = [e for e in self.events(opened(self.file(b"".join(lines)))) if e["k"] == kind]
        self.assertEqual(len(got), 1)
        return got[0]

    def longest(self):
        """(kind, key) and the text that comes of one that is far too long."""
        patch = [{"oldStart": 1, "newStart": 1, "lines": ["+" + LONG]}]
        plan = self.one("plan", call(1, tool="TodoWrite", todos=[{"content": LONG, "status": LONG}] * 60))
        self.assertEqual(len(plan["items"]), number(re.search(r"in their order, (\d+) at most", PAGE)[1]))
        run = self.one("call", call(1, LONG, description=LONG))
        failed = f"FAILED a/test_x.py::{'x' * 900}\n1 failed, 2 passed in 0.10s\n"
        return {("say", "text"): self.one("say", said(1, {"type": "text", "text": LONG}))["text"],
                ("call", "cmd"): run["cmd"], ("call", "for"): run["for"],
                ("call", "path"): self.one("call", call(1, tool="Read", file_path=LONG))["path"],
                ("call", "what"): self.one("call", call(1, tool="Grep", pattern=LONG))["what"],
                ("call", "name"): self.one("call", call(1, tool=LONG))["name"],
                ("done", "diff"): self.one("done", call(1, tool="Edit", file_path="a"), answer(1, "ok", structuredPatch=patch))["diff"],
                ("done", "out"): self.one("done", call(1), answer(1, LONG))["out"],
                ("test", "names[]"): self.one("test", call(1, "pytest"), answer(1, failed))["names"][0],
                ("plan", "items[].text"): plan["items"][0]["text"], ("plan", "items[].is"): plan["items"][0]["is"],
                ("gap", "name"): self.one("gap", line({"type": LONG}))["name"]}

    def test_each_limit_is_the_one_of_the_reader(self):
        want, got = limits(), {key: len(text) for key, text in self.longest().items()}
        self.assertEqual(sorted(want), sorted({**got, **FIXED}))
        self.assertEqual({key: want[key] for key in got}, got)

    def test_each_reason_of_a_gap_is_on_the_page(self):
        lines = {"compacted": line({"type": "system", "subtype": "compact_boundary"}), "retry": line({"type": "system", "subtype": "api_error"}),
                 "unknown": line({"type": "a new kind"}), "unreadable": b"no json\n", "odd": line({"type": "assistant"}), "too long": b"[" * (5 << 20) + b"\n"}
        got = {self.one("gap", content)["why"] for content in lines.values()}
        got |= {e["why"] for e in self.events(opened(self.file(call(1)), **{"from": 5, "mark": 1})) if e["k"] == "gap"}
        self.assertEqual(got, set(re.findall(r"^\| `([\w ]+)` \|", PARTS["gap"].split("What happened |")[1], re.M)))

    def test_the_longest_line_is_the_one_of_the_page(self):
        megabytes, most = re.search(r"longer than (\d+) MB \(([\d ]+) bytes\)", PAGE).groups()
        most = number(most)
        self.assertEqual(int(megabytes) << 20, most)
        for more, kind in ((0, "say"), (1, "gap")):
            short = said(1, {"type": "text", "text": "word "})
            self.one(kind, short.replace(b"word ", b"word " + b"y" * (most + more - len(short) + 1)))

    def test_the_format_is_the_one_of_the_page(self):
        hello = json.loads(self.run_reader().stdout.splitlines()[0])
        self.assertEqual(int(re.search(r"It describes format (\d+)\.", PAGE)[1]), hello["v"])
        self.assertEqual(int(re.search(r"`v` \|.*the format, (\d+) \|", PAGE)[1]), hello["v"])


if __name__ == "__main__":
    unittest.main()
