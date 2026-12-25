#!/usr/bin/env python3
"""Random passwords in the forms in which they stand in files, code, headers and commands: none may show, not even in part.
Run: ORK_READ=<program> python3 -I blood/tests/test_passwords.py -v

A password that looks like `<name>`, `$NAME` or `./name` is a known limit in docs/events.md and not tried. SEED and COUNT choose other passwords and how many. A form writes its value as its language does, with its escapes."""
import json
import os
import random
import re
import shlex
import sys
import unittest
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_reader import LETTERS, Reader, call, line, opened

SETS = [LETTERS, LETTERS[:26] + "0123456789", LETTERS[:52], LETTERS + "!@#$%^&*", LETTERS + "!@#$%^&*()-_=+", LETTERS + "!@#$%^&*()[]{}<>,;:",
        LETTERS + "+/=", "".join(map(chr, range(33, 127)))]
NAMES = ["password", "DB_PASSWORD", "db_pass", "MYSQL_PWD", "apiKey", "api-key", "client_secret", "authToken", "passphrase", "ENCRYPTION_KEY",
         "smtp.password", "credential", "AWS_SECRET_ACCESS_KEY", "dbPassword"]


def upper(name):
    return re.sub("[.-]", "_", re.sub("([a-z])([A-Z])", r"\1_\2", name)).upper()


def word(name):
    return re.sub("[.-]", "_", name)


def quoted(value):
    return json.dumps(value)


def in_json(value, times):
    for _ in range(times):
        value = json.dumps({"a": 1, "body": value})
    return value


def no_quote_first(value):
    return value[0] not in "'\""


def no_single(value):
    return "'" not in value and "\\" not in value


def plain_yaml(value):
    return value[0] not in "'\"[]{}>|*&!%#`@,?:-" and not value.endswith(":")


def raw_address(value):
    return not set(value) & set("'\"<>`") and not re.match(r"\d*[/?#]", value)


TEXTS = {
    "env file": (lambda n, v: f"A=1\n{upper(n)}={v}\nB=2", no_quote_first),
    "env file, quoted": (lambda n, v: f"A=1\n{upper(n)}={quoted(v)}\nB=2", None),
    "json": (lambda n, v: json.dumps({"u": "a", n: v, "z": 1}), None),
    "json, compact": (lambda n, v: json.dumps({"u": "a", n: v, "z": 1}, separators=(",", ":")), None),
    "json in a string": (lambda n, v: in_json(json.dumps({n: v, "q": 2}), 1), None),
    "json in a string in a string": (lambda n, v: in_json(json.dumps({n: v, "q": 2}), 2), None),
    "yaml": (lambda n, v: f"db:\n  {n}: {v}\n  port: 5", plain_yaml),
    "yaml, single quotes": (lambda n, v: "db:\n  {}: '{}'\n  port: 5".format(n, v.replace("'", "''")), None),
    "yaml, double quotes": (lambda n, v: f"db:\n  {n}: {quoted(v)}\n  port: 5", None),
    "toml": (lambda n, v: f"[db]\n{n} = {quoted(v)}\nport = 5", None),
    "toml, single quotes": (lambda n, v: f"[db]\n{n} = '{v}'\nport = 5", no_single),
    "ini": (lambda n, v: f"[db]\n{n} = {v}\nport = 5", no_quote_first),
    "python call": (lambda n, v: f"connect(user='a', {word(n)}={v!r}, port=5)", None),
    "python dict": (lambda n, v: repr({"u": "a", n: v, "z": 1}), None),
    "pair": (lambda n, v: f'("{n}", {quoted(v)})', None),
    "javascript": (lambda n, v: "const c = {{ {}: '{}', z: 1 }}".format(word(n), v.replace("\\", "\\\\").replace("'", "\\'")), None),
    "go": (lambda n, v: f"{word(n)} := {quoted(v)}", None),
    "arrow": (lambda n, v: f"'{n}' => '{v}',", no_single),
    "header": (lambda n, v: f"GET /\nX-{n}: {v}\nHost: a", no_quote_first),
    "authorization": (lambda n, v: f"GET /\nAuthorization: Bearer {v}\nHost: a", None),
    "header in a printed command": (lambda n, v: f"curl -H \"Authorization: Basic {quoted(v)[1:-1]}\" http://a", None),
    "address": (lambda n, v: f"postgres://app:{urllib.parse.quote(v, safe='')}@db:5/x", None),
    "address, not encoded": (lambda n, v: f"postgres://app:{v}@db:5/x", raw_address),
    "query of an address": (lambda n, v: f"https://h/x?a=1&{n}={urllib.parse.quote(v, safe='')}&b=2", None),
    "option": (lambda n, v: f"x --{n} {shlex.quote(v)} -v", lambda v: v[0] != "-"),
    "option with =": (lambda n, v: f"x --{n}={shlex.quote(v)} -v", None),
    "option in a list": (lambda n, v: json.dumps(["x", "--" + n, v, "-v"]), lambda v: v[0] != "-"),
    "sshpass -p": (lambda n, v: f"sshpass -p {shlex.quote(v)} ssh h", lambda v: v[0] != "-"),
    "mysql -p": (lambda n, v: f"mysql -u root -p{shlex.quote(v)} db", None),
    "curl -u": (lambda n, v: f"curl -u {shlex.quote('me:' + v)} http://a", None),
    "xml": (lambda n, v: "<c><{0}>{1}</{0}></c>".format(n, v.replace("&", "&amp;").replace("<", "&lt;")), None),
    "kubernetes": (lambda n, v: f"- name: {upper(n)}\n  value: {quoted(v)}\n- name: X", None),
    "connection string": (lambda n, v: f"Server=db;Uid=app;Pwd={v};", lambda v: no_quote_first(v) and ";" not in v),
}
PLACEHOLDER = re.compile(r"<[a-z_ -]+>|<[A-Z_-]+>|\{[a-z_.]+\}|\$\{\w+\}|\.\.?/[\w./-]+|\$[A-Z_][A-Z0-9_]*\W*|\$(?i:\w*(pass|pwd|token|secret|key)\w*)\W*")
SPACED = {"export", "in front", "option", "option with =", "sh -c"}
COMMANDS = {
    "export": lambda n, v: f"export {upper(n)}={shlex.quote(v)}; make x",
    "in front": lambda n, v: f"cd a && {upper(n)}={shlex.quote(v)} ./go --fast",
    "option": lambda n, v: f"x --{n} {shlex.quote(v)} && y",
    "option with =": lambda n, v: f"x --{n}={shlex.quote(v)}|y",
    "sh -c": lambda n, v: f"sh -c {shlex.quote(upper(n) + '=' + shlex.quote(v) + ' ./go')}",
    "docker -e": lambda n, v: f"docker run -e {shlex.quote(upper(n) + '=' + v)} image",
    "curl -d": lambda n, v: f"curl -d {shlex.quote(json.dumps({n: v}))} http://a",
    "curl -H": lambda n, v: f"curl -H {shlex.quote('Authorization: Bearer ' + v)} http://a",
    "curl -u": lambda n, v: f"curl -u {shlex.quote('me:' + v)} http://a",
    "file in a command": lambda n, v: f"cat > a.txt <<'E'\nA=1\n{upper(n)}={v}\nB=2\nE",
    "python -c": lambda n, v: f"python3 -c {shlex.quote(f'connect(password={v!r})')}",
}


class Passwords(Reader):
    def setUp(self):
        super().setUp()
        self.random = random.Random(int(os.environ.get("SEED", "1")))
        self.each = int(os.environ.get("COUNT", "8800")) // (len(TEXTS) + len(COMMANDS)) + 1

    def pick(self, form, fits, more=""):
        """(password, the text of form with it) often enough; not one whose letters stand in the form itself."""
        out = []
        while len(out) < self.each:
            letters = self.random.choice(SETS) + self.random.choice(["", more])
            value = "".join(self.random.choice(letters) for _ in range(self.random.choice([8, 10, 12, 14, 16, 20, 24, 32])))
            name = self.random.choice(NAMES)
            empty = urllib.parse.unquote(form(name, "[hidden]"))
            if not PLACEHOLDER.fullmatch(value) and (not fits or fits(value)) and not any(value[i:i + 4] in empty for i in range(len(value) - 3)):
                out.append((value, form(name, value)))
        return out

    def check(self, form, cases, shown):
        self.assertEqual(len(cases), len(shown))
        left = [(text, now) for (value, text), now in zip(cases, shown) if any(value[i:i + 4] in now for i in range(len(value) - 3))]
        self.assertEqual(left[:3], [], f"{len(left)} of {len(cases)} show in the form: {form}")

    def test_texts(self):
        for name, (form, fits) in TEXTS.items():
            with self.subTest(name):
                cases = self.pick(form, fits)
                self.check(name, cases, [e["text"] for e in self.events(*(line({"do": "pass", "e": {"k": "x", "text": t}}) for _, t in cases))])

    def test_commands(self):
        for name, form in COMMANDS.items():
            with self.subTest(name):
                cases = self.pick(form, lambda v: v[0] != "-" and (name != "file in a command" or no_quote_first(v)), "  '\"" if name in SPACED else "")
                got = self.events(opened(self.file(b"".join(call(i, t) for i, (_, t) in enumerate(cases)))))
                self.check(name, cases, [e.get("cmd", "") for e in got if e["k"] == "call"])


if __name__ == "__main__":
    unittest.main()
