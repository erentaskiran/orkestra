#!/usr/bin/env python3
"""Tests for the contract of the live agent events: docs/events.md and the data in cli/references/agent-events/.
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


PAGE = os.path.join(harness.ROOT, "docs", "events.md")
DATA = os.path.join(harness.CLI, "references", "agent-events")
KINDS = {"hello", "end", "unit", "say", "call", "done", "test", "use", "plan", "host", "gap"}
CASES = {"half-line", "long-line", "restart", "unknown-kind", "orphan-result", "long-output", "time-order", "cut-secret", "closed"}
ROW = re.compile(r"^\| `([\w.\[\]]+)` \| (text|number|flag|list|object) \| (required|optional) \| *(\d*)[^|\n]*\|", re.M)
TYPES = {"text": str, "number": (int, float), "flag": bool}
ESC = "\x1b[01;31m\x1b[K"
FORMS = {"plain": r"^[^=:]*\{\{secret", "name": r"\b[A-Z_]+=[\"']?\{\{secret", "json": r"(?<!\\)\": ?\"\{\{secret",
         "json-in-string": r"\\\": ?\\\"\{\{secret", "yaml": r"(?m)^\s*[\w-]+: [\"']?\{\{secret", "header": r"(?i)(authorization: \w+|key:) \{\{secret",
         "address": r"://[^/\s]*:\{\{secret\}\}@", "option": r"--[\w-]+[ =]\{\{secret", "colour": r"\x1b\[[\d;]*m"}
ESCAPES = {"json": 1, "json-in-string": 2}
TOKENS = ("gho_", "ghu_", "ghs_", "ghr_", "glpat-", "sk-proj-", "xoxb-", "xoxp-")
SHUT = ("/work/app/.env", "cat .env.local", "/work/app/server.pem", "/work/app/tls.key", "cat ~/keys/id_ed25519", "/root/.ssh/known_hosts",
        "ls ~/.ssh", "~/.config/gh/hosts.yml", "ls /root/.config/gh", "cat /proc/self/environ", "grep NAME /proc/1/environ", "env",
        "env | grep TOKEN", "cd /work && printenv | sort", "export -p", "echo $GITHUB_TOKEN", "gh auth token", "journalctl --user -n 50",
        "sudo dmesg", "tail -n 20 /var/log/messages")
OPEN = ("/work/app/src/environment.py", "src/config/app.py", "docs/keys.md", "python3 -m unittest tests.test_env", "git log --oneline",
        "src/tokens.py", "cat build/test.log")
PROMPTS = r"^user message(\.content(\[\](\.text)?)?)?$|^(?!user |assistant )\S+ .*(?i:content|prompt|\btext)"
NEVER = PROMPTS + r"|^\S+ (cwd|gitBranch|toolUseResult|attachment|env|settings)\b"
SHOWN_KEYS = ("file_path", "notebook_path", "path", "description")
PLACE_KEYS = (*SHOWN_KEYS[:3], "command")
PLAIN_WORDS = "src/tokens.py:12: 3 passed in 0.12s"


def leaves(value, path=""):
    """(path, value) of everything in value that is no object and no list, such as ("steps[].text", "read")."""
    if isinstance(value, dict):
        for key, v in value.items():
            yield from leaves(v, f"{path}.{key}" if path else key)
    elif isinstance(value, list):
        for v in value:
            yield from leaves(v, f"{path}[]")
    else:
        yield path, value


def strings(value):
    return [v for _, v in leaves(value) if isinstance(v, str)]


def escaped(text, times=1):
    """text as it stands in a JSON string, or for times=2 in a JSON string inside another."""
    for _ in range(times):
        text = json.dumps(text)[1:-1]
    return text


def parsed(line):
    try:
        return json.loads(line)
    except ValueError:
        return None


class Issue747Events(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.files = {name: harness.read_file(os.path.join(DATA, name)) for name in ("rules.json", "secrets.json")}
        self.page = harness.read_file(PAGE)
        cases = {os.path.basename(p) for p in glob.glob(os.path.join(DATA, "sessions", "*"))}
        missing = [name for name, text in {"docs/events.md": self.page, **self.files}.items() if not text]
        self.assertEqual(missing + sorted(CASES - cases), [], "the contract of the agent events is missing")
        self.rules = json.loads(self.files["rules.json"])
        self.list = json.loads(self.files["secrets.json"])
        self.secrets = {name: "".join(parts) for name, parts in self.list["secrets"].items()}
        self.kinds = {kind: {key: (type_, need, int(limit or 0)) for key, type_, need, limit in ROW.findall(body)}
                      for kind, body in re.findall(r"^#+ `(\w+)`\n(.*?)(?=^#|\Z)", self.page, re.M | re.S)}
        self.sessions, self.expected = {}, {}
        for case in sorted(cases):
            names = sorted(glob.glob(os.path.join(DATA, "sessions", case, "session*.jsonl")), key=lambda name: (len(name), name))
            for name in (*names, os.path.join(DATA, "sessions", case, "expected.jsonl")):
                self.files[os.path.relpath(name, DATA)] = harness.read_file(name)
            self.sessions[case] = [self.fill(harness.read_file(name)) for name in names]
            self.expected[case] = [json.loads(line) for line in self.files[f"sessions/{case}/expected.jsonl"].splitlines()]

    def fill(self, text):
        """text with {{<name of a secret>}} as that secret and {{x*<n>}} as n letters x."""
        return re.sub(r"\{\{(?:x\*(\d+)|([\w-]+))\}\}", lambda m: "x" * int(m[1]) if m[1] else escaped(self.secrets[m[2]]), text)

    def hide(self, text):
        for rule in self.rules["secrets"]:
            text = re.sub(rule["pattern"], lambda m: (m.groupdict().get("keep") or "") + rule.get("mark", self.rules["mark"]), text)
        return text

    def shut(self, place):
        return any(re.search(p, place) for p in self.rules["closed"])

    def leaks(self, *texts):
        """The secrets of which 8 characters in a row stand in one of texts."""
        return sorted(name for name, value in self.secrets.items()
                      if any(value[i:i + 8] in text for i in range(len(value) - 7) for text in texts))

    def misfits(self, event):
        """What event has that its table in the page does not allow."""
        rows = self.kinds.get(event.get("kind"))
        if rows is None:
            return [f"no kind {event.get('kind')}"]
        out = [f"{key} is required" for key, (_, need, _) in rows.items() if need == "required" and re.fullmatch(r"\w+", key) and key not in event]
        for key, value in leaves({k: v for k, v in event.items() if k != "kind"}):
            type_, _, limit = rows.get(key, (None, None, 0))
            if type_ not in TYPES or not isinstance(value, TYPES[type_]) or type_ == "number" and isinstance(value, bool):
                out.append(f"{key} is {type(value).__name__}, the page says {type_}")
            elif type_ == "text" and len(value) > limit:
                out.append(f"{key} has {len(value)} characters, the limit is {limit}")
        return out

    def read(self, case):
        """(facts, texts that no event may show, how many results are to be withheld, for each session file the (time, text) that events show)."""
        files, most = self.sessions[case], self.rules["line_max"]
        limits = {limit for rows in self.kinds.values() for type_, _, limit in rows.values() if type_ == "text"}
        lines = [line for text in files for line in text.split("\n") if line]
        read = [[e for e in (parsed(line) for line in text.split("\n") if len(line) <= most) if isinstance(e, dict)] for text in files]
        entries = [e for part in read for e in part]
        unread = [s for line in lines if len(line) > most or parsed(line) is None for s in re.findall(r'[^"\\]{12,}', line)]
        take, allowed, never = self.rules["take"], [], []
        for e in entries:
            for path, value in leaves(e):
                if isinstance(value, str):
                    (allowed if path in take.get(e.get("type"), ()) else never).append(value)
        never = [s for s in never + unread if len(s) >= 12 and not any(s[:40] in a for a in allowed)]
        blocks = [b for e in entries for b in self.blocks(e)]
        calls = {b["id"]: dict(leaves(b["input"])) for b in blocks if b.get("type") == "tool_use"}
        results = [(b["tool_use_id"], strings(b.get("content"))) for b in blocks if b.get("type") == "tool_result"]
        closed = {i for i, given in calls.items() if any(self.shut(given[k]) for k in PLACE_KEYS if k in given)}
        held = [(i, texts) for i, texts in results if i in closed or i not in calls]
        kept = [t for _, texts in held for t in texts] + [v for i in closed for k, v in calls[i].items() if k not in SHOWN_KEYS and isinstance(v, str)]
        never += [line.strip() for t in kept for line in t.splitlines() if len(line.strip()) >= 8]
        commands = {i for i, given in calls.items() if "command" in given} - closed
        due = [[(e.get("timestamp", ""), t) for e in part for t in self.open_texts(e, commands) if t.strip()] for part in read]
        stamps = [stamp for part in due for stamp, _ in part]
        asked = {e.get("type") for e in entries for path, _ in leaves(e) if re.search(PROMPTS, f"{e.get('type')} {path}")}
        facts = {"half-line": parsed(files[-1].split("\n")[-1] or "0") is None, "long-line": any(len(line) > most for line in lines),
                 "restart": len(files) > 1 and not files[1].startswith(files[0]), "unknown-kind": asked >= {"user", "system"} and
                 any(e.get("type") not in (*take, "system") for e in entries),
                 "orphan-result": any(i not in calls for i, _ in results), "time-order": stamps != sorted(stamps),
                 "long-output": any(len(t) > max(limits) for i, texts in results if (i, texts) not in held for t in texts),
                 "closed": {k for i in closed for k in calls[i]} >= {"command", "file_path"} and any("toolUseResult" in e for e in entries),
                 "cut-secret": any(0 <= a.find(v) <= n - 8 and n < a.find(v) + len(v) for a in allowed for v in self.secrets.values() for n in limits)}
        return facts, never, len({i for i, _ in held}), due

    def blocks(self, entry):
        content = (entry.get("message") or {}).get("content")
        return content if isinstance(content, list) else []

    def open_texts(self, entry, commands):
        """The texts of entry that events have to show: what the agent says, and the output of commands."""
        for block in self.blocks(entry):
            if entry["type"] == "assistant" and block.get("type") == "text":
                yield block["text"]
            elif block.get("tool_use_id") in commands:
                yield from (value for path, value in leaves(block.get("content")) if path in ("", "[].text"))

    def test_the_page_has_a_table_for_each_kind(self):
        self.assertEqual(sorted(KINDS - {kind for kind, rows in self.kinds.items() if rows}), [], "kinds without a table in docs/events.md")
        self.assertEqual([f"{kind}.{key}" for kind, rows in self.kinds.items() for key, row in rows.items() if row[0] == "text" and not row[2]], [],
                         "texts without a limit")

    def test_the_rules_name_the_closed_places_and_leave_prompts_out(self):
        self.assertIs(type(self.rules.get("version")), int, "the version of the rules")
        self.assertEqual([p for p in SHUT if not self.shut(p)], [], "closed places that no rule names")
        self.assertEqual([p for p in OPEN if self.shut(p)], [], "open places that a rule closes")
        self.assertEqual([f"{type_} {path}" for type_, paths in self.rules["take"].items() for path in paths if re.search(NEVER, f"{type_} {path}")], [],
                         "prompts, system texts, environment and copies that a rule takes")

    def test_the_rules_give_the_expected_answer_for_each_secret(self):
        shapes = {label: [n for n, v in self.secrets.items() if rx.search(v)] for label, rx in guards.SECRET_PATTERNS}
        self.assertEqual([label for label, names in shapes.items() if not names], [], "forms of tokens that ork knows and no secret has")
        free = set(self.secrets) - {n for names in shapes.values() for n in names}
        self.assertTrue(free, "no secret without a known form, such as a password")
        self.assertEqual([n for n, v in self.secrets.items() if len(v) < 16], [], "too short to know a half of it")
        rows = [(row, name) for row in self.list["cases"] for name in row["of"]]
        held = {(row["form"], name) for row, name in rows if not row.get("limit") and re.search(FORMS.get(row["form"], ""), row["text"])}
        owed = {(form, name) for form in FORMS for name in self.secrets if form not in ("plain", "colour") or name not in free}
        self.assertEqual(sorted(owed - held), [], "forms without a case that hides the secret")
        for row, name in rows:
            with self.subTest(form=row["form"], secret=name):
                self.assertIn("{{secret}}", row["text"])
                parts = [escaped(part, ESCAPES.get(row["form"], 0)) for part in self.list["secrets"][name]]
                shown = row["shown"].replace("{{secret}}", "".join(parts))
                for value in ("".join(parts), *([] if row.get("limit") else [ESC.join(parts)])):
                    self.assertEqual(self.hide(row["text"].replace("{{secret}}", value)), shown)
                if self.leaks(shown):
                    self.assertTrue(row.get("limit") and row["limit"] in self.page, f"no known limit in docs/events.md: {row}")
        self.assertEqual(self.hide(PLAIN_WORDS), PLAIN_WORDS)
        self.assertEqual([t for t in TOKENS if "a1B2" in self.hide(f"it is {t}{'a1B2' * 9} here")], [], "tokens in running text that the rules show")

    def test_the_expected_events_keep_to_the_format_and_show_what_is_open(self):
        for case, events in self.expected.items():
            with self.subTest(case=case):
                facts, never, held, due = self.read(case)
                self.assertTrue(facts.get(case, True), f"the session files do not show this case: {facts}")
                self.assertEqual([(e, why) for e in events for why in self.misfits(e)], [])
                self.assertEqual([(e["kind"], e.get("format")) for e in events[:1]], [("hello", 1)])
                texts = strings(events)
                self.assertEqual(self.leaks(*texts), [], "secrets in the expected events")
                self.assertEqual([s[:80] for s in never if any(s[:40] in t for t in texts)], [], "texts that may not leave the session file")
                self.assertGreaterEqual(sum(e.get("withheld") is True for e in events), held, "events that say that something was withheld")
                if facts["long-line"]:
                    self.assertIn("gap", [e["kind"] for e in events])
                if case == "cut-secret":
                    self.assertIn(self.rules["mark"], "\n".join(texts))
                self.assertNotIn([], due, "a session file has no text that an event has to show")
                at = 0
                for text in [self.hide(text).strip() for part in due for _, text in part]:
                    ends = (text.splitlines()[0][:40], text.splitlines()[-1][-40:])
                    found = [i for i, e in enumerate(events[at:], at) if any(end in t for end in ends for t in strings(e))]
                    self.assertTrue(found, f"no event from number {at} on shows this text, in the order of the file: {ends}")
                    at = found[0]
        for name, text in self.files.items():
            with self.subTest(file=name):
                self.assertEqual(guards.secret_hits("+" + text.replace("\n", "\n+"), []), [], "ork refuses to commit this file")
                self.assertEqual(re.findall(r"/(?:home|Users)/\S{0,20}", text), [], "a path of a real person")

    def test_a_secret_in_an_expected_event_is_found(self):
        for name, value in self.secrets.items():
            half = len(value) // 2
            for piece in (value, value[:half], value[half:]):
                with self.subTest(secret=name, piece=piece):
                    self.assertIn(name, self.leaks(*strings([*self.expected["closed"], {"kind": "say", "text": f"it is {piece}."}])))


if __name__ == "__main__":
    unittest.main()
