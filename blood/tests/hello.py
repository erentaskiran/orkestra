#!/usr/bin/env python3
"""Starts the packed reader once and looks at its first answer. Run: python3 -I blood/tests/hello.py <folder, such as cli/bin of a package>"""
import json
import os
import subprocess
import sys
import zlib

RULES = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "rules.json")


def main(folder):
    reader, rules = os.path.join(folder, "ork-read"), os.path.join(folder, "ork-read.rules.json")
    with open(rules, "rb") as f, open(RULES, "rb") as g:
        text = f.read()
        if text != g.read():
            raise SystemExit(f"{rules} is not blood/rules.json")
    if os.stat(reader).st_mode & 0o777 != 0o755:
        raise SystemExit(f"{reader} has the mode {os.stat(reader).st_mode & 0o777:o}")
    if not os.path.getsize(os.path.join(folder, "ork-read.licences.txt")):
        raise SystemExit("the licences of the reader are empty")
    order = json.dumps({"do": "rules", **json.loads(text), "exact": []}).encode()
    done = subprocess.run([reader, "once"], input=order + b"\n", capture_output=True, timeout=20)
    said = [json.loads(line) for line in done.stdout.splitlines()]
    if done.returncode or [e.get("k") for e in said] != ["hello", "end"] or said[0]["rules"] != zlib.crc32(order):
        raise SystemExit(f"{reader} ends with {done.returncode} and says {said}: {done.stderr.decode(errors='replace')[:300]}")
    print(f"ork-read {said[0]['reader']} says hello")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    main(sys.argv[1])
