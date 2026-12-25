#!/usr/bin/env python3
"""Tests that the texts for the AppArmor profile do each step below /etc/apparmor.d with root rights (#729).
Run: python3 -I cli/tests/sandbox/test_probe_apparmor_root.py -v"""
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
SUDO = """#!/bin/sh
chmod -R u+w {etc}
ORK_TEST_ROOT=1 "$@"
code=$?
chmod -R a-w {etc}
exit $code
"""
PARSER = """#!{python}
import json, os, sys
if not os.environ.get("ORK_TEST_ROOT"):
    sys.exit("apparmor_parser: Permission denied")
flag, path = sys.argv[1:]
base = os.path.basename(path)
with open({kernel!r}) as f:
    kernel = json.load(f)
with open(path) as f:
    names = [line.split()[1] for line in f if line.startswith("profile ")]
if flag == "-R":
    kernel = {{k: v for k, v in kernel.items() if k not in names}}
elif not os.path.exists(os.path.join(os.path.dirname(path), "disable", base)):
    kernel.update(dict.fromkeys(names, base))
with open({kernel!r}, "w") as f:
    json.dump(kernel, f)
"""


class Issue729AsAUser(harness.Rounds):
    def setUp(self):
        super().setUp()
        self.etc, self.kernel = os.path.join(self.d, "apparmor.d"), os.path.join(self.d, "kernel.json")
        stubs = os.path.join(self.d, "stubs")
        for name, text in (("sudo", SUDO.format(etc=self.etc)),
                           ("apparmor_parser", PARSER.format(python=sys.executable, kernel=self.kernel)),
                           ("bwrap-none", "#!/bin/sh\nexit 1\n")):
            self.write(os.path.join(stubs, name), text)
            os.chmod(os.path.join(stubs, name), 0o755)
        self.write(os.path.join(self.env["ORK_PROC_ROOT"], "sys", "kernel", "apparmor_restrict_unprivileged_userns"), "1\n")
        self.env.update(PATH=stubs + os.pathsep + self.env["PATH"], ORK_BWRAP=os.path.join(stubs, "bwrap-none"),
                        ORK_GH=os.path.join(self.d, "no-gh"))
        self.addCleanup(self.lock, "u+w")

    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def lock(self, mode):
        if os.path.isdir(self.etc):
            subprocess.run(["chmod", "-R", mode, self.etc], check=True)

    def machine(self, old):
        self.lock("u+w")
        subprocess.run(["rm", "-rf", self.etc], check=True)
        os.makedirs(os.path.join(self.etc, "disable"))
        if old:
            self.write(os.path.join(self.etc, OLD), "profile bwrap {\n}\nprofile unpriv_bwrap {\n}\n")
        self.write(self.kernel, json.dumps({"bwrap": OLD, "unpriv_bwrap": OLD} if old else {}))
        self.lock("a-w")
        return self.found()

    def found(self):
        with open(self.kernel) as f:
            return sorted(os.listdir(self.etc)), os.listdir(os.path.join(self.etc, "disable")), json.load(f)

    def paste(self, text):
        p = subprocess.run(["sh"], input=text.replace(ETC, self.etc), env=self.env, cwd=self.d, capture_output=True,
                           text=True, errors="replace", timeout=60)
        self.assertNotIn("ermission denied", p.stdout + p.stderr, text)

    @unittest.skipIf(os.getuid() == 0, "root writes into a folder without write permission")
    def test_every_step_runs_as_root(self):
        fix = next(x for x in json.loads(self.ork("setup"))["needs"] if x["id"] == "userns")["fix"]
        with open(os.path.join(harness.ROOT, "docs", "setup.md"), encoding="utf-8") as f:
            blocks = [x for x in re.findall(r"```\w*\n(.*?)```", f.read(), re.S) if ETC in x]
        self.assertTrue(blocks)
        for old in (False, True):
            with self.subTest(old_profile=old):
                before = self.machine(old)
                self.paste(fix)
                want = (sorted(["bwrap", "disable", *([OLD] if old else [])]), [OLD] if old else [], {"bwrap": "bwrap"})
                self.assertEqual(self.found(), want)
                for block in blocks:
                    self.paste(block)
                    self.assertEqual(self.found(), before)


if __name__ == "__main__":
    unittest.main()
