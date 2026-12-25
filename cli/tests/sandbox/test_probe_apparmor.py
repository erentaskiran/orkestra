#!/usr/bin/env python3
"""Tests for the nested sandbox under AppArmor: the row `userns` of `ork setup`, `ork loop runner --check`, the docs (#729).
Run: python3 -I cli/tests/sandbox/test_probe_apparmor.py -v"""
import json
import os
import re
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import harness


ETC = "/etc/apparmor.d"
OLD = "bwrap-userns-restrict"
OLD_TEXT = "profile bwrap /usr/bin/bwrap flags=(attach_disconnected) {\n}\nprofile unpriv_bwrap {\n}\n"
PROFILE = """abi <abi/4.0>,
include <tunables/global>
profile bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,
  include if exists <local/bwrap>
}"""
BWRAP = """#!/bin/sh
if [ -n "$ORK_TEST_IN_BWRAP" ]; then echo 'bwrap: No permissions to create a new namespace' >&2; exit 1; fi
ORK_TEST_IN_BWRAP=1 exec {python} {fake} "$@"
"""
SUDO = """#!/bin/sh
echo "$@" >> {log}
exec "$@"
"""
PARSER = """#!{python}
import json, os, re, sys
flags = [a for a in sys.argv[1:] if a.startswith("-")]
remove = any(re.fullmatch("--remove|-[A-Za-z]*R[A-Za-z]*", a) for a in flags)
replace = any(re.fullmatch("--replace|-[A-Za-z]*r[A-Za-z]*", a) for a in flags)
with open({kernel!r}) as f:
    kernel = json.load(f)
wrong = False
for path in (a for a in sys.argv[1:] if not a.startswith("-")):
    folder, base = os.path.split(os.path.abspath(path))
    with open(path) as f:
        names = re.findall(r"(?m)^\\s*profile (\\S+)", f.read())
    if remove:
        wrong |= not set(names) <= set(kernel)
        kernel = {{k: v for k, v in kernel.items() if k not in names}}
    elif os.path.exists(os.path.join(folder, "disable", base)):
        print("Skipping profile in disable:", base, file=sys.stderr)
    elif not replace and set(names) & set(kernel):
        wrong = True
    else:
        kernel.update(dict.fromkeys(names, base))
with open({kernel!r}, "w") as f:
    json.dump(kernel, f)
sys.exit(wrong)
"""


def words(text):
    return " ".join(text.split())


class Issue729AppArmor(harness.CheckRounds):
    def setUp(self):
        super().setUp()
        self.etc, self.kernel, self.asked = (os.path.join(self.d, x) for x in ("apparmor.d", "kernel.json", "sudo.log"))
        self.program("sudo", SUDO.format(log=self.asked))
        self.program("apparmor_parser", PARSER.format(python=sys.executable, kernel=self.kernel))
        self.env.update(PATH=self.stubs + os.pathsep + self.env["PATH"], ORK_GH=os.path.join(self.d, "no-gh"))
        self.sealed()

    def program(self, name, text):
        path = os.path.join(self.stubs, name)
        self.write(path, text)
        os.chmod(path, 0o755)
        return path

    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def no_nested(self, restricted):
        self.env["ORK_BWRAP"] = self.program("bwrap-one", BWRAP.format(python=sys.executable, fake=self.bin("fake_bwrap.py")))
        self.restrict(restricted)

    def restrict(self, value):
        self.write(os.path.join(self.env["ORK_PROC_ROOT"], "sys", "kernel", "apparmor_restrict_unprivileged_userns"), value + "\n")

    def userns(self):
        return next(x for x in json.loads(self.ork("setup"))["needs"] if x["id"] == "userns")

    def nested_calls(self):
        return [(x["options"], x["command"]) for x in self.calls("bwrap") if x["command"][:1] == [self.env["ORK_BWRAP"]]]

    def test_restricted_check_starts_no_round(self):
        self.no_nested("1")
        self.userns()
        asked = self.nested_calls()
        out = self.check(1)
        self.assertEqual(self.lines(out).get("nested-userns"), "FAIL", out)
        line = next(x for x in out.splitlines() if x.startswith("FAIL nested-userns"))
        for part in ("AppArmor", "ork setup"):
            self.assertIn(part, line)
        self.assertEqual(self.calls("claude"), [])
        self.assertEqual(asked, self.nested_calls()[len(asked):], "ork setup and the check start bwrap in bwrap differently")
        self.assertEqual(len(asked), 1, asked)
        self.assert_blocked([k for k, v in self.lines(out).items() if v == "FAIL"])
        self.assertFalse(os.path.exists(self.asked), "ork ran sudo")

    def test_another_reason_stays_a_warning(self):
        self.no_nested("0")
        row = self.userns()
        self.assertEqual((row["ok"], row["fix"]), (False, None), row)
        self.env["ORK_SOCAT"] = "ork-test-no-such-socat"
        out = self.check(1)
        self.assertEqual(self.lines(out).get("nested-userns"), "warn", out)
        self.assertIn("sandbox.enableWeakerNestedSandbox", out)
        with open(os.path.join(self.env["ORK_STATE"], "runner-check.json")) as f:
            self.assertIs(json.load(f)["enableWeakerNestedSandbox"], True)

    def machine(self, old):
        subprocess.run(["rm", "-rf", self.etc], check=True)
        os.makedirs(os.path.join(self.etc, "disable"))
        if old:
            self.write(os.path.join(self.etc, OLD), OLD_TEXT)
        self.write(self.kernel, json.dumps({"bwrap": OLD, "unpriv_bwrap": OLD} if old else {}))
        return self.found()

    def found(self):
        """(the text of each file in apparmor.d, the names in disable/ that lead to a file, the profiles in the kernel)"""
        files = {}
        for name in set(os.listdir(self.etc)) - {"disable"}:
            with open(os.path.join(self.etc, name)) as f:
                files[name] = words(f.read())
        off = os.path.join(self.etc, "disable")
        with open(self.kernel) as f:
            return files, {x: os.path.exists(os.path.join(off, x)) for x in os.listdir(off)}, json.load(f)

    def page(self, name):
        with open(os.path.join(harness.ROOT, "docs", name), encoding="utf-8") as f:
            return f.read()

    def paste(self, text):
        p = subprocess.run(["sh"], input=text.replace(ETC, self.etc) + "\necho still-open\n", env=self.env, cwd=self.d,
                           capture_output=True, text=True, errors="replace", timeout=60)
        self.assertTrue(p.stdout.endswith("still-open\n"), f"the shell ended:\n{text}\n{p.stdout}\n{p.stderr}")
        return p.stdout + p.stderr

    def test_fix_and_the_way_back(self):
        self.restrict("1")
        row = self.userns()
        self.assertEqual((row["ok"], row["fix"]), (True, None), row)
        self.no_nested("1")
        row = self.userns()
        self.assertIs(row["ok"], False, row)
        page, reference = (self.page(name) for name in ("setup.md", "cli.md"))
        self.assertEqual([x for x in reference.splitlines() if "(a real start of `bwrap`)" in x], [], "docs/cli.md has the old meaning of `userns`")
        told = ("No permissions to create a new namespace", "bwrap", "every program", "user namespaces", "Ubuntu")
        for text, parts in ((row["text"], told), (page, ("AppArmor", "every program"))):
            for part in parts:
                self.assertIn(part.lower(), words(text).lower())
        blocks = [x for x in re.findall(r"```\w*\n(.*?)```", page, re.S) if ETC in x]
        for old in (False, True):
            with self.subTest(old_profile=old):
                self.machine(old)
                want = ({"bwrap": words(PROFILE), **({OLD: words(OLD_TEXT)} if old else {})}, {OLD: True} if old else {}, {"bwrap": "bwrap"})
                for time in ("first", "second"):
                    said = self.paste(row["fix"])
                    self.assertEqual(self.found(), want, f"after the {time} paste, which said:\n{said}")
                ends = []
                for block in blocks:
                    before = self.machine(old)
                    self.paste(row["fix"])
                    said = self.paste(block)
                    ends.append((self.found() == before, block, self.found(), said))
                self.assertTrue(any(x[0] for x in ends), f"no shell block of docs/setup.md takes the profile back: {ends}")


if __name__ == "__main__":
    unittest.main()
