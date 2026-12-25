#!/usr/bin/env python3
"""Secrets beside each name, with quotes inside, in headers and in keys that are cut: none may show, and what stands beside them has to stay.
Run: ORK_READ=<program> python3 -I blood/tests/test_forms.py -v"""
import json
import os
import shlex
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_reader import Reader, call, line, opened

NAMES = ("DB_PASSWORD", "MYSQL_PASSWD", "passphrase", "DB_SECRET", "client_secret", "clientSecret", "GH_TOKEN", "API_KEY", "apiKey", "PGPASSWORD",
         "AWS_SECRET_ACCESS_KEY", "secret-key", "PRIVATE_KEY", "credential", "api-key", "db.password", "providers.consul.token")
VALUE = "Tq8-mZ2.vK9_rL4!wN7"
SPACED = "Tq8mZ2 vK9rL4 wN7pX3"
NAMED = {"name": "{name}={value}", "quoted": "{name}=\"{value}\"", "json": "{{\"{name}\": \"{value}\"}}",
         "json-in-string": "{{\\\"{name}\\\": \\\"{value}\\\"}}", "yaml": "{name}: {value}", "option": "run --{name} {value}",
         "option-equals": "run --{name}={value}", "option-quoted": "run --{name} \"{value}\""}
ORDINARY = ("max_tokens=200000", "MAX_TOKENS=200000", "\"max_tokens\": 200000,", "--max-tokens 200000", "token_count: 48213",
            "sort_key=created_at_desc", "def read_token(path):", "if token == expected_value:", "{\"Authorization\": \"Bearer \" + key, \"n\": 1}")
TOKENS = ("gho_", "ghu_", "ghs_", "ghr_", "glpat-", "sk-proj-", "xoxb-", "xoxp-")
BODY = ("MIIfakeBodyAq8Zm2Vk9RL4wn7Px3", "Jd6Hs1Fg5madeUpMiddle0YaUeOiT", "Kc3Lv8Nb2madeUpLast7Qw4Er9Ty=")
KEY = "PRIVATE KEY-----"
HOST = "api.example.com"


def pieces(value):
    return [value[i:i + 8] for i in range(len(value) - 7)]


def wrapped(text):
    return {"plain": text, "json": json.dumps({"note": text}), "json in a string": json.dumps({"body": json.dumps({"note": text})}),
            "yaml": "note: |\n" + "".join(f"  {x}\n" for x in text.split("\n"))}


class Forms(Reader):
    def check(self, cases):
        """Each case: its name, the text, what may not show, what has to stay."""
        got = self.events(*(line({"do": "pass", "e": {"text": text}}) for _, text, _, _ in cases))
        self.assertEqual(len(got), len(cases))
        for (name, text, secret, stays), event in zip(cases, got):
            with self.subTest(name, text=text):
                self.assertEqual([x for x in secret if x in event["text"]], [])
                self.assertEqual([x for x in stays if x not in event["text"]], [])

    def test_each_name_in_each_form(self):
        self.check([(f"{name}, {form}", text.format(name=name, value=value), pieces(value), []) for name in NAMES for form, text in NAMED.items()
                    for value in (VALUE, SPACED) if value == VALUE or "quoted" in form])

    def test_ordinary_words_stay(self):
        self.check([(text, text, [], [text]) for text in ORDINARY])

    def test_each_start_of_a_token(self):
        self.check([(start, f"it is {start}{'a1B2' * 9} here", ["a1B2"], ["it is ", " here"]) for start in TOKENS])

    def test_a_quote_inside_a_value(self):
        cases = []
        for quote, other in ("'\"", "\"'"):
            value = f"Tq8mZ2vK{quote}wN7pX3rL4hB6"
            body = json.dumps({"client_secret": value})
            escaped = value.replace("\"", "\\\"")
            for form, text in {"json": body, "json in a string": json.dumps({"body": body}), "twice in a string": json.dumps({"log": json.dumps({"body": body})}),
                               "name": f"DB_PASSWORD={value}", "name, escaped": f"DB_PASSWORD=Tq8mZ2vK\\{quote}wN7pX3rL4hB6", "yaml": f"password: {value}",
                               "option": f"run --api-key {value}", "quoted": f"password={other}{value}{other}", "quoted, escaped": f"password=\"{escaped}\""}.items():
                cases.append((f"{form} {quote}", text, ["Tq8mZ2vK", "wN7pX3rL4hB6"], []))
        cases.append(("a backslash at the end", json.dumps({"body": json.dumps({"token": "Tq8mZ2vK\\", "note": "kept"})}), ["Tq8mZ2vK"], ["kept"]))
        cases.append(("a doubled quote", "password: 'Tq8mZ2vK''wN7pX3rL4hB6'", ["Tq8mZ2vK", "wN7pX3rL4hB6"], ["password: '[hidden]'"]))
        self.check(cases)

    def test_a_quote_and_a_blank_inside_a_value_of_a_command(self):
        cases = []
        for value in ("Tq8m'K9rL b7;c5 wN7p", "'Tq8mZ2 wN7p", "\"'Tq8mZ2'>K9rL", "\"Tq8m'K9rL b7c5", "Tq8mZ2 wN7p'", "'Tq8m Z2vK'", "\\'Tq8m Z2vK|c5b7"):
            word = shlex.quote(value)
            for form in (f"export DB_PASS={word}; make", f"cd a && DB_PASS={word} make", f"x --password {word} -v; make", f"x --password={word} -v; make",
                         f"sshpass -p {word} ssh h; make", f"curl -u {shlex.quote('me:' + value)} h; make"):
                cases.append((form, form))
                if "curl" not in form:
                    cases.append(("sh -c", f"sh -c {shlex.quote(form)}"))
        got = self.events(opened(self.file(b"".join(call(i, text) for i, (_, text) in enumerate(cases)))))
        for (form, text), event in zip(cases, [e for e in got if e["k"] == "call"], strict=True):
            with self.subTest(form, text=text):
                self.assertEqual([x for x in ("Tq8m", "K9rL", "wN7p", "Z2vK", "b7", "c5") if x in event["cmd"]], [])
                self.assertIn("make", event["cmd"])

    def test_a_quoted_value_in_a_header(self):
        cases = [("basic", "curl -H 'Authorization: Basic Zm9vOmJhcg==' -d 'x=1'", ["Zm9vOmJhcg"], ["-d 'x=1'"])]
        for value in ("Tq8mZ2vK9rL4wN7pX3", SPACED):
            for header, text in (("Authorization", f"Token token=\"{value}\""), ("Authorization", f"Token token='{value}'"), ("Authorization", f"token=\"{value}\""),
                                 ("Authorization", f"token = \"{value}\""), ("Authorization", f"Bearer \"{value}\""), ("Proxy-Authorization", f"Custom key=\"{value}\""),
                                 ("Authorization", f"Digest username=\"a\", response=\"{value}\""), ("Cookie", f"a=1; session=\"{value}\"; b=2")):
                whole = f"{header}: {text}"
                option = "curl -H \"{}\" https://{}".format(whole.replace("\"", "\\\""), HOST)
                fields = json.dumps({header: text, "host": HOST})
                forms = {"plain": f"{whole}\nHost: {HOST}", "option": option, "option in json": json.dumps({"command": option}), "json": fields,
                         "json in a string": json.dumps({"body": fields})}
                if "'" not in whole:
                    forms["option, single quotes"] = f"curl -H '{whole}' https://{HOST}"
                cases += [(form, given, pieces(value), [HOST]) for form, given in forms.items()]
                cases.append(("cut", whole.rstrip("\"'"), pieces(value), []))
        self.check(cases)

    def test_a_key_that_is_cut(self):
        cases, before = [], "the key follows here"
        for count in range(1, len(BODY) + 1):
            for end in ("\n", "\\n"):
                text = end.join([before, "-----BEGIN " + KEY, *BODY[:count]])
                cases += [(f"{count} lines, {form}", given, [p for x in BODY[:count] for p in pieces(x)], [before]) for form, given in wrapped(text).items()]
        for start in range(len(BODY)):
            text = "\n".join([before, *BODY[start:], "-----END " + KEY])
            cases += [(f"from line {start}, {form}", given, [p for x in BODY[start:] for p in pieces(x)], [before]) for form, given in wrapped(text).items()]
        self.check(cases)


if __name__ == "__main__":
    unittest.main()
