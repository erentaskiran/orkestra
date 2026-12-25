#!/usr/bin/env python3
"""Tests of the built reader. All content is made up. Run: ORK_READ=<program> python3 -I blood/tests/test_reader.py -v

texts.json      texts and what has to come of them; `text` is a list of parts, so that no line here looks like a real secret
commands.json   commands whose output is never shown, and ones whose output is
session.jsonl   a session, and in events.jsonl every event of it
These files are the contract: change an answer only on purpose."""
import json
import os
import random
import resource
import subprocess
import tempfile
import threading
import time
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
READER = os.path.abspath(os.environ.get("ORK_READ") or os.path.join(HERE, "..", "out", "ork-read"))
MEMORY = 64 << 20
LETTERS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"


def read(name):
    with open(os.path.join(HERE, name), encoding="utf-8") as f:
        return f.read()


RULES = json.loads(read("../rules.json"))


def line(x):
    return (json.dumps(x, separators=(",", ":"), ensure_ascii=False) + "\n").encode()


def rules(**more):
    return line({"do": "rules", **RULES, "exact": [], **more})


def opened(path, unit="u", **more):
    return line({"do": "open", "u": unit, "path": path, "from": 0, "mark": None, "cli": "claude", **more})


def said(i, *blocks):
    return line({"type": "assistant", "timestamp": "2026-01-01T10:00:00.250Z",
                 "message": {"id": f"m{i}", "usage": {"input_tokens": 1, "output_tokens": 2}, "content": list(blocks)}})


def call(i, command="ls"):
    return said(i, {"type": "tool_use", "id": f"toolu_{i:08}", "name": "Bash", "input": {"command": command}})


def answer(i, text="ok"):
    return line({"type": "user", "timestamp": "2026-01-01T10:00:01.000Z",
                 "message": {"content": [{"type": "tool_result", "tool_use_id": f"toolu_{i:08}", "content": text}]}})


def limit():
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY, MEMORY))


class Reader(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ork-read-")
        self.addCleanup(tmp.cleanup)
        self.top = tmp.name

    def file(self, content, name="session"):
        path = os.path.join(self.top, name)
        with open(path, "wb") as f:
            f.write(content)
        return path

    def run_reader(self, *orders, mode="once", head=None):
        return subprocess.run([READER, mode], input=(rules() if head is None else head) + b"".join(orders), capture_output=True, timeout=60,
                              preexec_fn=limit)

    def events(self, *orders, **more):
        p = self.run_reader(*orders, **more)
        self.assertEqual((p.returncode, p.stderr), (0, b""))
        out = [json.loads(x) for x in p.stdout.splitlines()]
        self.assertEqual((out[0]["k"], out[-1]), ("hello", {"k": "end"}))
        return out[1:-1]


class Secrets(Reader):
    def test_texts(self):
        contract = json.loads(read("texts.json"))
        texts = ["".join(c["text"]) for c in contract["cases"]]
        got = self.events(*(line({"do": "pass", "e": {"k": "x", "text": t}}) for t in texts), head=rules(exact=["".join(x) for x in contract["exact"]]))
        self.assertEqual(len(got), len(texts))
        for case, event in zip(contract["cases"], got):
            with self.subTest(case["name"]):
                self.assertEqual(event["text"], case["want"])

    def test_commands(self):
        contract = json.loads(read("commands.json"))
        for kind in ("closed", "open"):
            commands = contract[kind]
            got = self.events(opened(self.file(b"".join(call(i, c) + answer(i, "plain words") for i, c in enumerate(commands)))))
            done = [e for e in got if e["k"] == "done"]
            self.assertEqual(len(done), len(commands))
            for command, event in zip(commands, done):
                with self.subTest(command):
                    self.assertEqual((event.get("closed"), event.get("out")), (1, None) if kind == "closed" else (None, "plain words"))

    def test_an_answer_to_an_unknown_call_shows_nothing(self):
        got = self.events(opened(self.file(answer(7, "plain words"))))
        self.assertEqual([(e["k"], e["closed"], "out" in e) for e in got], [("done", 1, False)])

    def test_no_half_of_a_secret_stays_at_a_cut(self):
        rnd = random.Random(7)
        for most in (1000, 3000, 4000):
            lines, secrets = [], []
            for k in range(100):
                secret = "".join(rnd.choice(LETTERS) for _ in range(36))
                text = "x" * (most - 60 + k) + " ghp_" + secret + " " + "y " * 4000
                lines += [call(2 * k, text), answer(2 * k, text), said(2 * k + 1, {"type": "text", "text": text})]
                secrets.append(secret)
            shown = json.dumps(self.events(opened(self.file(b"".join(lines)))))
            self.assertEqual([s for s in secrets if s[:8] in shown or s[-8:] in shown], [])

    def test_a_private_key_goes_as_a_whole_and_in_parts(self):
        rnd = random.Random(8)
        key = ["".join(rnd.choice(LETTERS + "+/") for _ in range(70)) for _ in range(20)]
        whole = ["-----BEGIN OPENSSH " + "PRIVATE KEY-----", *key, "-----END OPENSSH " + "PRIVATE KEY-----"]
        for name, lines in (("whole", whole), ("numbered", [f"{i}\t{x}" for i, x in enumerate(whole)]), ("middle", key[5:15]),
                            ("diff", ["+" + x for x in key[5:15]])):
            with self.subTest(name):
                shown = json.dumps(self.events(line({"do": "pass", "e": {"text": "\n".join(lines)}})))
                self.assertEqual([x for x in key if x[5:30] in shown], [])


class Format(Reader):
    def test_every_event_of_a_session(self):
        p = self.run_reader(opened(os.path.join(HERE, "session.jsonl"), "L1/u2"))
        self.assertEqual((p.returncode, p.stdout.decode().splitlines()[1:-1]), (0, read("events.jsonl").splitlines()))

    def test_sum(self):
        path = os.path.join(HERE, "session.jsonl")
        p = self.run_reader(opened(path, "L1/u2", t0=1767261600, step=10), line({"do": "close", "u": "L1/u2"}), mode="sum")
        self.assertEqual(json.loads(p.stdout.splitlines()[1]), json.loads(read("sum.json")))

    def test_hello_has_the_checksum_of_the_rules_without_the_secrets(self):
        want = zlib.crc32(rules().rstrip(b"\n"))
        for exact in ([], ["a secret", "one more"]):
            hello = json.loads(self.run_reader(head=rules(exact=exact)).stdout.splitlines()[0])
            self.assertEqual((hello["k"], hello["v"], hello["rules"]), ("hello", 1, want))

    def test_pass_hides_in_every_value(self):
        event = {"k": "unit", "cmd": 'x --password hunter2-Blue "q"', "n": [1, 2.5, None, {'a"b': "/home/anna/x"}]}
        want = {"k": "unit", "cmd": 'x --password [hidden] "q"', "n": [1, 2.5, None, {'a"b': "~/x"}]}
        self.assertEqual(self.events(line({"do": "pass", "e": event})), [want])

    def test_refusals(self):
        path = opened(self.file(call(1)))
        for name, head, orders in (("no rules", b"", [path]), ("unknown rule", rules(new_rule=1), []), ("other version", rules(v=2), []),
                                   ("empty word", rules(flag=[""]), []), ("no JSON", None, [b"xx\n"]), ("unknown order", None, [line({"do": "x"})]),
                                   ("no path", None, [line({"do": "open", "u": "x"})]), ("other CLI", None, [opened("x", cli="other")])):
            with self.subTest(name):
                p = self.run_reader(*orders, head=head)
                self.assertEqual((p.returncode, p.stderr[:10]), (1, b"ork-read: "))
                self.assertNotIn(b'"call"', p.stdout)
        for missing in set(RULES) - {"v"}:
            with self.subTest(missing=missing):
                p = self.run_reader(head=line({"do": "rules", "exact": [], **{k: v for k, v in RULES.items() if k != missing}}))
                self.assertEqual((p.returncode, p.stdout), (1, b""))


class Files(Reader):
    def test_resume_gives_the_same_rest(self):
        content = b"".join(call(i) + answer(i, "line\n" * i) for i in range(60))
        path, mark = self.file(content), zlib.crc32(content[:256])
        full = self.events(opened(path))
        for place in sorted({int(e["at"].split(":")[1]) for e in full})[::11]:
            rest = [e for e in full if int(e["at"].split(":")[1]) > place]
            self.assertEqual(self.events(opened(path, **{"from": place, "mark": mark})), rest)
        for place, other in ((100, mark), (int(full[9]["at"].split(":")[1]), 5), (1 << 40, mark)):
            got = self.events(opened(path, **{"from": place, "mark": other}))
            self.assertEqual((got[0]["why"], got[1:]), ("file changed", full))

    def test_only_plain_files_are_opened(self):
        path = self.file(call(1))
        os.symlink(path, os.path.join(self.top, "link"))
        os.mkfifo(os.path.join(self.top, "pipe"))
        places = [os.path.join(self.top, x) for x in ("link", "pipe", "none", "")] + ["/dev/zero"]
        self.assertEqual(self.events(*map(opened, places)), [])

    def test_huge_input_in_64_mb(self):
        huge = b'{"type":"user","x":"' + b"a b " * (25 << 20) + b'"}\n'
        got = self.events(opened(self.file(call(1) + huge + answer(1))))
        self.assertEqual([e["k"] for e in got], ["call", "use", "gap", "done"])
        self.assertEqual((got[2]["why"], got[2]["bytes"]), ("too long", len(huge) - 1))
        deep = b'{"type":"user","message":{"content":' + b"[" * 2_000_000 + b"\n"
        self.assertEqual([e.get("why") for e in self.events(opened(self.file(deep + call(1))))], ["unreadable", None, None])
        got = self.events(opened(self.file(call(1) + answer(1, "word Token9 = abc/def " * 150_000))))
        self.assertLess(len(json.dumps(got[-1])), 5000)

    def test_no_text_is_slow(self):
        for part in ("token", "token ", "password='", "a@", "://", "-----BEGIN PRIVATE KEY", "-----END ", "\x1b]", "\u0131", "aB3", "ghp_", "--token ",
                     "--", '"--token",', "sshpass -p ", "mysql ", "os.environ", 'sh -c "env '):
            text = (part * (480_000 // len(part)))
            path = self.file(call(1, text) + answer(1) + call(2) + answer(2, text))
            start = time.monotonic()
            self.assertEqual(len(self.events(opened(path))), 6)
            with self.subTest(part):
                self.assertLess(time.monotonic() - start, 2)

    def test_damaged_files(self):
        rnd = random.Random(int(os.environ.get("SEED", "1")))
        lines = read("session.jsonl").encode().splitlines(keepends=True)
        orders = []
        for n in range(400):
            b = bytearray(b"".join(rnd.choice(lines) for _ in range(rnd.randrange(1, 30))))
            for _ in range(rnd.choice([1, 3, 20])):
                i = rnd.randrange(len(b))
                b[i:i + rnd.choice([0, 1, 40])] = rnd.choice([b'"', b"\\", b"{", b"]", b"\\ud83d", b"\xc3", b"\n", b"\0", b"[" * 5000, b""])
            orders += [opened(self.file(b[:len(b) - rnd.choice([0, 1, 7])], str(n))), line({"do": "close", "u": "u"})]
        for mode in ("once", "sum"):
            self.assertGreater(len(self.events(*orders, mode=mode)), 100)


class Follow(Reader):
    def follow(self, *orders):
        p = subprocess.Popen([READER, "follow"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        p.stdin.write(rules() + b"".join(orders))
        p.stdin.flush()
        return p

    def test_a_file_that_grows_and_starts_again(self):
        rnd = random.Random(3)
        content = b"".join(call(i) + answer(i) for i in range(40))
        path = self.file(content)
        want = self.events(opened(path))
        self.file(b"")
        p = self.follow(opened(path))
        got, enough = [], threading.Event()

        def collect():
            for x in p.stdout:
                got.append(json.loads(x))
                if len(got) > len(want) + 4:
                    enough.set()
        thread = threading.Thread(target=collect)
        thread.start()
        at = 0
        while at < len(content):
            n = rnd.randint(1, len(content) // 6)
            with open(path, "ab") as f:
                f.write(content[at:at + n])
            at += n
            time.sleep(rnd.random() / 5)
        time.sleep(1)
        self.file(call(1) + answer(1))
        self.assertTrue(enough.wait(20))
        p.stdin.close()
        self.assertEqual(p.wait(10), 0)
        thread.join()
        keys = [{k: v for k, v in e.items() if k != "at"} for e in got[1:]]
        self.assertEqual(keys[:len(want)], [{k: v for k, v in e.items() if k != "at"} for e in want])
        self.assertEqual([e.get("why", e["k"]) for e in keys[len(want):]], ["file changed", "call", "use", "done"])

    def test_ends_when_the_window_is_gone(self):
        p = self.follow(opened(self.file(call(1))))
        p.stdout.readline()
        p.stdout.close()
        p.wait(10)
        p.stdin.close()


if __name__ == "__main__":
    unittest.main()
