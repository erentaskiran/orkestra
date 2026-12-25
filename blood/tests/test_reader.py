#!/usr/bin/env python3
"""Tests of the built reader. All content is made up. Run: ORK_READ=<program> python3 -I blood/tests/test_reader.py -v

texts.json      texts and what has to come of them; `text` is a list of parts, so that no line here looks like a real secret
                an answer that still shows its secret names the known limit in `limit`
commands.json   commands whose output is never shown, ones whose output is, and known limits
sessions/       a folder for each case: session.jsonl, for one also session-2.jsonl with its later content, and in events.jsonl every line that comes of it
secrets.json    made-up secrets in parts. In sessions/ {{name}} stands for one of them and {{x*300}} for 300 letters x
sum.json        the summary of sessions/everything
docs/events.md describes the format. These files are the contract: change an answer only on purpose."""
import json
import os
import random
import re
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


SECRETS = {name: "".join(parts) for name, parts in json.loads(read("secrets.json")).items()}
CASES = sorted(os.listdir(os.path.join(HERE, "sessions")))


def session(case, name="session.jsonl"):
    """A file of a case with its marks filled in."""
    return re.sub(r"\{\{(?:x\*(\d+)|([\w-]+))\}\}", lambda m: "x" * int(m[1]) if m[1] else json.dumps(SECRETS[m[2]])[1:-1], read(f"sessions/{case}/{name}"))


def line(x):
    return (json.dumps(x, separators=(",", ":"), ensure_ascii=False) + "\n").encode()


def rules(**more):
    return line({"do": "rules", **RULES, "exact": [], **more})


def opened(path, unit="u", **more):
    return line({"do": "open", "u": unit, "path": path, "from": 0, "mark": None, "cli": "claude", **more})


def said(i, *blocks):
    return line({"type": "assistant", "timestamp": "2026-01-01T10:00:00.250Z",
                 "message": {"id": f"m{i}", "usage": {"input_tokens": 1, "output_tokens": 2}, "content": list(blocks)}})


def call(i, command="ls", tool="Bash", **more):
    return said(i, {"type": "tool_use", "id": f"toolu_{i:08}", "name": tool, "input": {"command": command, **more} if tool == "Bash" else more})


def answer(i, text="ok", **detail):
    return line({"type": "user", "timestamp": "2026-01-01T10:00:01.000Z", **({"toolUseResult": detail} if detail else {}),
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

    def follow(self, *orders):
        p = subprocess.Popen([READER, "follow"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        p.stdin.write(rules() + b"".join(orders))
        p.stdin.flush()
        return p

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

    def shown(self, *calls):
        """For each call whether its output shows. A closed call must not show its command either."""
        got = self.events(opened(self.file(b"".join(calls))))
        for e in got:
            if e["k"] == "call" and "closed" in e:
                self.assertNotIn("cmd", e)
        self.assertEqual([e for e in got if e["k"] == "done" and ("closed" in e) == ("out" in e)], [])
        return ["out" in e for e in got if e["k"] == "done"]

    def test_commands(self):
        contract = json.loads(read("commands.json"))
        for kind, commands in (("closed", contract["closed"]), ("open", contract["open"]), ("limits", sum(contract["limits"].values(), []))):
            shown = self.shown(*(call(i, c) + answer(i, "plain words") for i, c in enumerate(commands)))
            self.assertEqual(len(shown), len(commands))
            self.assertEqual([c for c, out in zip(commands, shown) if out == (kind == "closed")], [], kind)

    def test_a_closed_place_in_any_tool(self):
        closed = [("Grep", {"pattern": "=", "glob": ".env*"}), ("Grep", {"pattern": "=", "path": "/w/.ssh"}), ("Grep", {"pattern": "=", "glob": "**/*.{js,pem}"}),
                  ("Glob", {"pattern": "**/.ssh/**"}), ("mcp__files__read", {"paths": [{"at": "/w/.netrc"}]}), ("mcp__shell__run", {"cmd": "cd x; env"}),
                  ("BashOutput", {"bash_id": "nobody"})]
        opened_ = [("Grep", {"pattern": "\\.env", "glob": "*.py"}), ("Grep", {"pattern": "=", "glob": "src/**/*.ts"}), ("Glob", {"pattern": "*.{js,ts}"}),
                   ("mcp__files__read", {"paths": ["/w/a.py"], "content": "about .env"})]
        for want, cases in ((False, closed), (True, opened_)):
            shown = self.shown(*(call(i, tool=t, **given) + answer(i, "plain words") for i, (t, given) in enumerate(cases)))
            self.assertEqual([c for c, out in zip(cases, shown) if out != want], [])

    def test_a_background_job_is_as_closed_as_its_call(self):
        for name, command, want in (("closed", "env", False), ("open", "make", True)):
            for form, said_, detail in (("in the text", "running with ID: b7x", {}), ("in the result", "started", {"backgroundTaskId": "b7x"})):
                with self.subTest(name, form=form):
                    start = call(1, command, run_in_background=True) + answer(1, said_, **detail)
                    later = [call(2, tool="BashOutput", bash_id="b7x"), call(2, tool="TaskOutput", task_id="b7x"), call(2, "cat /tmp/tasks/b7x.output")]
                    self.assertEqual([self.shown(start, x, answer(2, "plain words"))[1] for x in later], [want] * 3)
                    self.assertEqual(self.shown(start, call(2, "cat b7x9.txt"), answer(2, "plain words"))[1], True)
                    for several in ("tail /tmp/tasks/*.output", "cat /tmp/tasks/b?x.output", "cd /tmp/tasks; cat *", "grep -r a /tmp/tasks", "cat $D/*.output"):
                        self.assertEqual(self.shown(start, call(2, several), answer(2, "plain words"))[1], want, several)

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

    def test_no_half_of_a_secret_stays_in_one_long_line(self):
        rnd = random.Random(9)
        token = "ghp" + "_" + "".join(rnd.choice(LETTERS) for _ in range(36))
        end = token[20:] + " " + "Ab1" * 21000
        text = "q " * 300_000 + token[:20] + end + " " + "w" * ((64 << 10) - len(end) - 1)
        got = self.events(opened(self.file(call(1) + answer(1, text))))
        self.assertNotIn(token[20:30], got[-1]["out"])

    def test_a_name_is_hidden_before_it_is_cut(self):
        token = "ghp" + "_" + LETTERS[:36]
        got = self.events(opened(self.file(line({"type": "x" * 30 + token}))))
        self.assertEqual((got[0]["why"], got[0]["name"]), ("unknown", "x" * 30 + "[hidden]"))

    def test_only_numbers_pass_as_numbers(self):
        for value in (b"1e.e-secretword", b"1-secret", b"-"):
            with self.subTest(value):
                read_ = b'{"type":"assistant","message":{"id":"m","content":[{"type":"tool_use","id":"t1","name":"Read","input":{"file_path":"a","offset":%s}}]}}\n' % value
                lines = answer(1, "x", file={"numLines": "N"}).replace(b'"N"', value)
                diff = answer(2, "x", structuredPatch=[{"oldStart": "N", "newStart": 1, "lines": ["+a"]}]).replace(b'"N"', value)
                p = self.run_reader(opened(self.file(read_ + call(1, tool="Read", file_path="a") + lines + call(2, tool="Edit", file_path="a") + diff)))
                self.assertNotIn(value, p.stdout)
                self.assertGreater(len([json.loads(x) for x in p.stdout.splitlines()]), 4)

    def test_a_private_key_goes_as_a_whole_and_in_parts(self):
        rnd = random.Random(8)
        key = ["".join(rnd.choice(LETTERS + "+/") for _ in range(70)) for _ in range(20)]
        whole = ["-----BEGIN OPENSSH " + "PRIVATE KEY-----", *key, "-----END OPENSSH " + "PRIVATE KEY-----"]
        for name, lines in (("whole", whole), ("numbered", [f"{i}\t{x}" for i, x in enumerate(whole)]), ("middle", key[5:15]),
                            ("diff", ["+" + x for x in key[5:15]])):
            with self.subTest(name):
                shown = json.dumps(self.events(line({"do": "pass", "e": {"text": "\n".join(lines)}})))
                self.assertEqual([x for x in key if x[5:30] in shown], [])

    def test_the_short_last_line_of_a_key(self):
        """No END follows, and each line can have something in front of it."""
        rnd = random.Random(9)
        fronts = {"plain": lambda i: "", "log": lambda i: "web_1  | ", "grep": lambda i: f"a/key:{i + 8}:", "diff": lambda i: "+", "quote": lambda i: "> ", "numbers": lambda i: f"{i + 8:6}\t"}
        for count in range(200):
            last = "".join(rnd.choice(LETTERS + "+/") for _ in range(rnd.randint(6, 60))) + "="
            key = ["".join(rnd.choice(LETTERS + "+/") for _ in range(64)) for _ in range(3)] + [last]
            for name, front in fronts.items():
                for end in ("\n", "\\n") if name == "plain" else ("\n",):
                    text = end.join(front(i) + x for i, x in enumerate(key))
                    with self.subTest(name, count=count):
                        self.assertNotIn(last[:6], self.events(line({"do": "pass", "e": {"text": text}}))[0]["text"])


class Format(Reader):
    def same(self, lines, case):
        """`rules` in hello changes with the rules, so it counts as 0 here."""
        lines[0] = re.sub(r'"rules":\d+', '"rules":0', lines[0])
        self.assertEqual(lines, session(case, "events.jsonl").splitlines())

    def test_every_event_of_each_session(self):
        for case in CASES:
            if case != "restart":
                with self.subTest(case):
                    p = self.run_reader(opened(self.file(session(case).encode()), "L1/u2"))
                    lines = p.stdout.decode().splitlines()
                    self.assertEqual((p.returncode, lines.pop()), (0, '{"k":"end"}'))
                    self.same(lines, case)

    def test_a_session_that_starts_again(self):
        want = session("restart", "events.jsonl").splitlines()
        p = self.follow(opened(self.file(session("restart").encode()), "L1/u2"))
        before = [x["k"] for x in map(json.loads, want)].index("gap")
        lines = [p.stdout.readline() for _ in range(before)]
        self.file(session("restart", "session-2.jsonl").encode())
        lines += [p.stdout.readline() for _ in want[before:]]
        p.stdin.close()
        self.same([x.decode().rstrip("\n") for x in lines], "restart")

    def test_sum(self):
        path = os.path.join(HERE, "sessions", "everything", "session.jsonl")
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
                                   ("empty word", rules(name=[""]), []), ("a name without a hook", rules(name=["salt"]), []),
                                   ("a flag nobody looks for", rules(program_flag=[["x", "zz", "both"]]), []), ("a place nobody looks for", rules(no_content_paths=["*"]), []), ("no JSON", None, [b"xx\n"]), ("unknown order", None, [line({"do": "x"})]),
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

    def test_the_longest_line(self):
        most = 4 << 20
        for more in (0, 1):
            with self.subTest(more=more):
                long = said(2, {"type": "text", "text": "word "}).rstrip(b"\n")
                filled = most + more - len(long)
                long = long.replace(b"word ", b"word " + b"y" * filled)
                content = call(1) + long + b"\n" + answer(1)
                path = self.file(content)
                full = self.events(opened(path))
                self.assertEqual([e.get("why", e["k"]) for e in full], ["call", "use", "too long", "done"] if more else ["call", "use", "say", "use", "done"])
                if not more:
                    self.assertEqual(len(full[2]["text"]) + full[2]["left"], len(b"word ") + filled)
                self.assertEqual(self.events(opened(path, **{"from": len(content) - len(answer(1)), "mark": zlib.crc32(content[:256])})), full[-1:])

    def test_no_text_is_slow(self):
        for part in ("token", "token ", "password='", "a@", "://", "-----BEGIN PRIVATE KEY", "-----END ", "\x1b]", "\u0131", "aB3", "ghp_", "--token ",
                     "--", '"--token",', "sshpass -p ", "mysql ", "os.environ", 'sh -c "env ',
                     "PASSWORD='\"'\"'", '\\"token\\": \\"', "password: |\n ", "Authorization: ", '["token", ', "password { ", "u:p@", "u:p@tcp(", "curl -u a ", "$(", "`", "(", "[a",
                     "/.e*", "{a,", ".{a,b}", "echo $", "env ", "sudo -u ", "-----END PRIVATE KEY-----\n", "abcdefghijklmnopqrstuvwxyz\n", "\u017f", '{"token":', '{"value":"x","name":"', "| token ", "**token** ", "`token`: `", "token {\n",
                     "://a:b@", "sudo -S ", "echo x|sudo -S ", "xK7#", "htpasswd -b ", '{"', "Ab1" * 30 + "\n", "<key>token</key>", "token = $'", "a.output", "/tasks/"):
            text = (part * (480_000 // len(part)))
            path = self.file(call(1, text) + answer(1) + call(2) + answer(2, text))
            start = time.monotonic()
            self.assertEqual(len(self.events(opened(path))), 6)
            with self.subTest(part):
                self.assertLess(time.monotonic() - start, 2)

    def test_no_command_is_slow(self):
        """Things in each other cost no more than one time their length. What is too much to follow is closed."""
        for part, end in (("-exec env A=1 sh x ", ""), ("env ", ""), ("sudo ", "ls"), ("sh -c ", "x"), ("$(echo ", ""), ("\"$(echo ", ""), ("`echo ", ""), ("(", ""), ("{ ", ""),
                          ("xargs ", "ls"), ("env -S ", "x"), ("<(cat ", ""), ("find . -exec ", "ls"), ("nice env A=$(", ""), ("exec $(which ", ""), ("\\\"", ""), ("a;env -u x ", "ls"),
                          ("ssh h ", "x"), ("docker exec x ", "ls"), ("${x:-", ""), ("eval \"", ""), ("{a,b}", ""), ("cat {", ""), ("<<E ", "")):
            times = {}
            for count in (30, 3000, 60_000):
                path = self.file(call(1, "find . " + part * count + end))
                start = time.monotonic()
                self.assertEqual([e["k"] for e in self.events(opened(path))], ["call", "use"])
                times[count] = time.monotonic() - start
            with self.subTest(part):
                self.assertLess(times[30], 0.2)
                self.assertLess(times[60_000], 2)

    def test_many_jobs_are_not_slow(self):
        jobs = b"".join(call(i, "make", run_in_background=True) + answer(i, f"ID: job{i:09}") for i in range(4000))
        path = self.file(jobs + b"".join(call(5000 + i, "echo " + "job0 " * 200_000) for i in range(5)))
        start = time.monotonic()
        self.assertEqual([e.get("closed") for e in self.events(opened(path)) if e["k"] == "call"][-5:], [1] * 5)
        self.assertLess(time.monotonic() - start, 2)

    def test_what_is_too_deep_is_closed(self):
        for part in ("$(echo ", "\"$(echo "):
            self.assertEqual(["closed" in e for e in self.events(opened(self.file(call(1, part * 5000)))) if e["k"] == "call"], [True])

    def test_damaged_files(self):
        rnd = random.Random(int(os.environ.get("SEED", "1")))
        lines = session("everything").encode().splitlines(keepends=True)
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

    def test_a_file_that_is_written_anew_in_its_place(self):
        for before, after in ((3, 8), (30, 40), (3, 3)):
            with self.subTest(before=before, after=after):
                path = self.file(b"".join(call(i, "old") for i in range(before)))
                p = self.follow(opened(path))
                seen = [json.loads(p.stdout.readline()) for _ in range(1 + 2 * before)]
                self.assertEqual({e["cmd"] for e in seen if e["k"] == "call"}, {"old"})
                self.file(b"".join(call(i, f"new{i}") for i in range(after)) + (b"" if after > before else call(99, "new99")))
                got = [json.loads(p.stdout.readline()) for _ in range(1 + 2 * after)]
                self.assertEqual((got[0]["k"], got[0]["why"]), ("gap", "file changed"))
                self.assertEqual([e["cmd"] for e in got if e["k"] == "call"], [f"new{i}" for i in range(after)])
                p.stdin.close()

    def test_ends_when_the_window_is_gone(self):
        p = self.follow(opened(self.file(call(1))))
        p.stdout.readline()
        p.stdout.close()
        p.wait(10)
        p.stdin.close()


if __name__ == "__main__":
    unittest.main()
