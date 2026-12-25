#!/usr/bin/env python3
"""More cases of the contract of the live agent events: names of secrets, prompts to tools, the keys of calls,
closed places in other keys and keys that are cut. Run: python3 -I cli/tests/repo/test_agent_events_cases.py -v"""
import fnmatch
import glob
import json
import os
import re
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


DATA = os.path.join(harness.CLI, "references", "agent-events")
PLACE_KEYS = ("file_path", "notebook_path", "path", "command")
NAMES = ("DB_PASSWORD", "MYSQL_PASSWD", "passphrase", "DB_SECRET", "client_secret", "clientSecret", "GH_TOKEN", "API_KEY",
         "apiKey", "PGPASSWORD", "AWS_SECRET_ACCESS_KEY", "secret-key", "PRIVATE_KEY", "credential", "api-key",
         "db.password", "providers.consul.token")
VALUE = "Tq8-mZ2.vK9_rL4!wN7"
SPACED = "Tq8mZ2 vK9rL4 wN7pX3"
NAMED = {"name": "{name}={value}", "quoted": "{name}=\"{value}\"", "json": "{{\"{name}\": \"{value}\"}}",
         "json-in-string": "{{\\\"{name}\\\": \\\"{value}\\\"}}", "yaml": "{name}: {value}",
         "option": "run --{name} {value}", "option-equals": "run --{name}={value}", "option-quoted": "run --{name} \"{value}\""}
QUOTED = ("quoted", "option-quoted")
SHUT = ("x=`cat .env`", "cat <`echo .env`", "docker run -v ~/.ssh:/k x", "docker run -v ~/.config:/k x", "x=`ls ~/.config`",
        "docker run -v /work/prod.env:/k x", "docker run -v /work/tls.key:/k x", "cat .env~", "cat .env-prod", "cat .env{,.local}",
        "x=`cat server.pem`", "curl file:///proc/self/environ", "cat ../../proc/self/environ", "docker run -v /proc:/p x",
        "docker run -v /var/log:/l x", "x=`ls /var/log`", "cat id_rsa_work", "env -u FOO", "env -uFOO | sort", "env --unset=FOO",
        "env --unset FOO", "env -i A=1", "env -C '/work/a b' > out", "FOO=1 env", "if true; then env; fi", "docker exec web env",
        "ssh box 'env'", "sudo -E env", "bash -ec 'printenv'", "x=`export -p`")
OPEN = ("env -u FOO make test", "env --unset=FOO make", "env A=1 make", "/usr/bin/env python3 run.py", "ls env", "make env",
        "python3 -m venv env", "node -e 'run(process.env.MODE)'", "src/vite.env.d.ts", "src/proc/list.py", "cat src/proc.py",
        "src/.configure.py", "ls /var/logs", "set -e", "export A=1", "grep keys src/monkey.py")
ORDINARY = ("max_tokens=200000", "MAX_TOKENS=200000", "\"max_tokens\": 200000,", "--max-tokens 200000", "token_count: 48213",
            "sort_key=created_at_desc", "def read_token(path):", "if token == expected_value:")
BODY = ("MIIfakeBodyAq8Zm2Vk9RL4wn7Px3", "Jd6Hs1Fg5madeUpMiddle0YaUeOiT", "Kc3Lv8Nb2madeUpLast7Qw4Er9Ty=")
OPENED = {"file_path": "path", "command": "command"}


def strings(value):
    if isinstance(value, (dict, list)):
        return [s for v in (value.values() if isinstance(value, dict) else value) for s in strings(v)]
    return [value] if isinstance(value, str) else []


class Issue747Cases(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.rules = json.loads(harness.read_file(os.path.join(DATA, "rules.json")))
        parts = json.loads(harness.read_file(os.path.join(DATA, "secrets.json")))["secrets"]
        secrets = {name: json.dumps("".join(value))[1:-1] for name, value in parts.items()}

        def fill(path):
            return re.sub(r"\{\{(?:x\*(\d+)|([\w-]+))\}\}", lambda m: "x" * int(m[1]) if m[1] else secrets[m[2]], harness.read_file(path))

        page = harness.read_file(os.path.join(harness.ROOT, "docs", "events.md"))
        row = re.compile(r"^\| `([\w.\[\]]+)` \| (\w+) \| (required|optional) \|", re.M)
        self.kinds = {kind: {key: (type_, need) for key, type_, need in row.findall(body)}
                      for kind, body in re.findall(r"^#+ `(\w+)`\n(.*?)(?=^#|\Z)", page, re.M | re.S)}
        self.sessions, self.expected = {}, {}
        for folder in glob.glob(os.path.join(DATA, "sessions", "*")):
            case = os.path.basename(folder)
            self.sessions[case] = [fill(path) for path in sorted(glob.glob(os.path.join(folder, "session*.jsonl")))]
            self.expected[case] = [json.loads(line) for line in fill(os.path.join(folder, "expected.jsonl")).splitlines()]

    def hide(self, text):
        for rule in self.rules["secrets"]:
            text = re.sub(rule["pattern"], lambda m: (m.groupdict().get("keep") or "") + rule.get("mark", self.rules["mark"]), text)
        return text

    def shut(self, place):
        return any(re.search(p, place) for p in self.rules["closed"])

    def entry(self, line):
        """The entry of a line of a session file that is read, else an empty one."""
        try:
            value = json.loads(line) if len(line) <= self.rules["line_max"] else {}
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    def blocks(self, entry):
        content = (entry.get("message") or {}).get("content")
        return content if isinstance(content, list) else []

    def test_a_value_beside_a_name_of_a_secret_is_hidden(self):
        for name in NAMES:
            for form, text in NAMED.items():
                for value in (VALUE, *([SPACED] if form in QUOTED else [])):
                    with self.subTest(name=name, form=form, value=value):
                        shown = self.hide(text.format(name=name, value=value))
                        self.assertEqual([value[i:i + 8] for i in range(len(value) - 7) if value[i:i + 8] in shown], [])
        for text in ORDINARY:
            with self.subTest(text=text):
                self.assertEqual(self.hide(text), text)

    def test_a_value_with_a_quote_inside_is_hidden_whole(self):
        for quote in ("'", "\""):
            value = f"Tq8mZ2vK{quote}wN7pX3rL4hB6"
            body = json.dumps({"client_secret": value})
            other = "'" if quote == "\"" else "\""
            escaped = value.replace("\"", "\\\"")
            forms = {"json": body, "json-in-string": json.dumps({"body": body}),
                     "json-twice-in-string": json.dumps({"log": json.dumps({"body": body})}),
                     "name": f"DB_PASSWORD={value}", "name-escaped": f"DB_PASSWORD=Tq8mZ2vK\\{quote}wN7pX3rL4hB6",
                     "yaml": f"password: {value}", "option": f"run --api-key {value}",
                     "quoted": f"password={other}{value}{other}", "quoted-escaped": f"password=\"{escaped}\""}
            for form, text in forms.items():
                with self.subTest(quote=quote, form=form):
                    shown = self.hide(text)
                    self.assertEqual([part for part in ("Tq8mZ2vK", "wN7pX3rL4hB6") if part in shown], [])
        after = json.dumps({"body": json.dumps({"token": "Tq8mZ2vK\\", "note": "kept"})})
        self.assertIn("kept", self.hide(after))
        self.assertEqual(self.hide("password: 'Tq8mZ2vK''wN7pX3rL4hB6'"), "password: '[secret]'")

    def test_a_quoted_value_in_a_header_is_hidden(self):
        for value in ("Tq8mZ2vK9rL4wN7pX3", SPACED):
            for header, text in (("Authorization", f"Token token=\"{value}\""), ("Authorization", f"Token token='{value}'"),
                                 ("Authorization", f"token=\"{value}\""), ("Authorization", f"token = \"{value}\""),
                                 ("Authorization", f"Bearer \"{value}\""), ("Proxy-Authorization", f"Custom key=\"{value}\""),
                                 ("Authorization", f"Digest username=\"a\", response=\"{value}\""),
                                 ("Cookie", f"a=1; session=\"{value}\"; b=2")):
                line = f"{header}: {text}"
                escaped = line.replace("\"", "\\\"")
                double = f"curl -H \"{escaped}\" https://api.example.com"
                forms = {"plain": f"{line}\nHost: api.example.com", "cut": line.rstrip("\"'"), "option": double,
                         "option-in-json": json.dumps({"command": double}),
                         "json": json.dumps({header: text, "host": "api.example.com"}),
                         "json-in-string": json.dumps({"body": json.dumps({header: text, "host": "api.example.com"})})}
                if "'" not in line:
                    forms["option-single"] = f"curl -H '{line}' https://api.example.com"
                for form, given in forms.items():
                    with self.subTest(text=line, form=form):
                        shown = self.hide(given)
                        self.assertEqual([value[i:i + 8] for i in range(len(value) - 7) if value[i:i + 8] in shown], [])
                        if form != "cut":
                            self.assertIn("api.example.com", shown)
        for text in ("curl -H 'Authorization: Basic [secret]' -d 'x=1'", "{\"Authorization\": \"Bearer \" + key, \"n\": 1}"):
            with self.subTest(text=text):
                self.assertEqual(self.hide(text.replace("[secret]", "Zm9vOmJhcg==")), text)

    def calls(self):
        """(case, entries of the case that are read, tool_use block) for every call."""
        for case, files in self.sessions.items():
            entries = [self.entry(line) for text in files for line in text.split("\n")]
            for entry in entries:
                for block in self.blocks(entry):
                    if block.get("type") == "tool_use":
                        yield case, entries, block

    def test_a_prompt_handed_to_a_tool_is_left_out(self):
        taken = {path for paths in self.rules["take"].values() for path in paths}
        self.assertEqual(taken & {"message.content[]", "message.content[].input", "message.content[].input.prompt"}, set())
        prompted = [(case, block) for case, _, block in self.calls() if len(block["input"].get("prompt", "")) >= 12]
        self.assertTrue(prompted)
        for case, block in prompted:
            shown = strings(self.expected[case])
            self.assertIn(block["id"], [e.get("id") for e in self.expected[case] if e["kind"] == "call"])
            self.assertEqual([line for line in block["input"]["prompt"].splitlines()
                              if len(line) >= 12 and any(line[:40] in t for t in shown)], [])

    def test_the_calls_have_a_place_for_what_the_window_shows(self):
        rows = self.kinds
        for key, row in {"id": ("text", "required"), "path": ("text", "optional"), "command": ("text", "optional"),
                         "edits[].old": ("text", "optional"), "edits[].new": ("text", "optional")}.items():
            self.assertEqual(rows["call"].get(key), row, key)
        self.assertEqual((rows["done"].get("id"), rows["done"].get("withheld")), (("text", "required"), ("flag", "optional")))
        self.assertEqual([rows["test"].get(key, ("",))[0] for key in ("passed", "failed")], ["number", "number"])
        shown = set()
        for case, entries, block in self.calls():
            with self.subTest(case=case, call=block["id"]):
                events = self.expected[case]
                at = [i for i, e in enumerate(events) if e["kind"] == "call" and e["id"] == block["id"]]
                self.assertEqual(len(at), 1)
                call, given = events[at[0]], block["input"]
                closed = any(self.shut(given[k]) for k in PLACE_KEYS if k in given)
                if closed:
                    self.assertNotIn("edits", call)
                    if "command" in given:
                        self.assertNotIn("command", call)
                    continue
                for key, field in OPENED.items():
                    if key in given:
                        self.assertTrue(call[field].startswith(self.hide(given[key])[:40]), field)
                        shown.add(block["name"])
                for key, field in (("old_string", "old"), ("new_string", "new")):
                    if key in given:
                        self.assertTrue(call["edits"][0][field].startswith(self.hide(given[key])[:40]), field)
                        shown.add(field)
        self.assertLessEqual({"Read", "Edit", "Bash", "old", "new"}, shown)
        for case, files in self.sessions.items():
            events = self.expected[case]
            for text in files:
                for line in text.split("\n"):
                    for block in self.blocks(self.entry(line)):
                        if block.get("type") == "tool_result":
                            ids = [(e["kind"], e.get("id")) for e in events]
                            self.assertIn(("done", block["tool_use_id"]), ids)
                            if ("call", block["tool_use_id"]) in ids:
                                self.assertLess(ids.index(("call", block["tool_use_id"])), ids.index(("done", block["tool_use_id"])))
        self.assertTrue([e for events in self.expected.values() for e in events if e["kind"] == "test" and {"passed", "failed"} <= set(e)])

    def test_a_closed_place_is_found_whatever_stands_beside_it(self):
        self.assertEqual([c for c in SHUT if not self.shut(c)], [], "closed commands that no rule names")
        self.assertEqual([c for c in OPEN if self.shut(c)], [], "open commands that a rule closes")

    def test_a_closed_place_is_found_in_every_key_that_names_one(self):
        places = self.rules["places"]
        self.assertLessEqual({"file_path", "notebook_path", "path", "command", "glob"}, set(places["*"]))
        self.assertIn("pattern", places["Glob"])
        self.assertNotIn("pattern", places["*"] + places.get("Grep", []))
        for glob_, closed in {".env*": True, "**/.env.local": True, "*.pem": True, "**/.ssh/**": True,
                              "*.py": False, "src/**/*.ts": False, "*.{js,ts}": False}.items():
            with self.subTest(glob=glob_):
                self.assertEqual(self.shut(glob_), closed)
        found = [(case, entries, b) for case, entries, b in self.calls() if b["name"] == "Grep"
                 and fnmatch.fnmatch(b["input"].get("glob", ""), ".env*") and not self.shut(b["input"]["path"])]
        self.assertTrue(found)
        for case, entries, block in found:
            results = [t for e in entries for b in self.blocks(e) if b.get("tool_use_id") == block["id"]
                       for t in strings(b["content"])]
            texts = strings(self.expected[case])
            self.assertEqual([line for r in results for line in r.splitlines() if len(line) >= 8 and any(line in t for t in texts)], [])
            self.assertEqual([e.get("withheld") for e in self.expected[case] if e["kind"] == "done" and e["id"] == block["id"]], [True])

    def test_a_key_that_is_cut_is_hidden(self):
        first = "-----BEGIN " + "PRIVATE KEY-----"
        last = "-----END " + "PRIVATE KEY-----"
        before = "the key follows here"
        forms = {"plain": lambda t: t, "json": lambda t: json.dumps({"note": t}),
                 "json-in-string": lambda t: json.dumps({"body": json.dumps({"note": t})}),
                 "yaml": lambda t: "note: |\n" + "".join(f"  {line}\n" for line in t.split("\n"))}
        for count in range(1, len(BODY) + 1):
            for end in ("\n", "\\n"):
                for form, wrap in forms.items():
                    with self.subTest(form=form, lines=count, end=end):
                        shown = self.hide(wrap(end.join([before, first, *BODY[:count]])))
                        self.assertEqual([line for line in BODY[:count] for i in range(len(line) - 7) if line[i:i + 8] in shown], [])
                        self.assertIn(before, shown)
        for start in range(len(BODY)):
            with self.subTest(start=start):
                shown = self.hide("\n".join([before, *BODY[start:], last]))
                self.assertEqual([line for line in BODY[start:] for i in range(len(line) - 7) if line[i:i + 8] in shown], [])
                self.assertIn(before, shown)


if __name__ == "__main__":
    unittest.main()
