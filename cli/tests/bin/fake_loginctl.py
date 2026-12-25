#!/usr/bin/env python3
"""A stand-in for `loginctl show-user [user] -p Linger [--value]` in ork loop SIM tests.
Linger comes from $HOME/.fake/linger ("yes" or "no"; absent means "yes"). Calls are logged to
$HOME/.fake/log/loginctl.jsonl."""
import os, sys
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fakelib


def main(a):
    fakelib.log("loginctl")
    if "show-user" not in a:
        print("fake loginctl: only show-user is supported", file=sys.stderr)
        return 1
    try:
        with open(fakelib.path("linger")) as f:
            linger = f.read().strip()
    except FileNotFoundError:
        linger = "yes"
    print(linger if "--value" in a else f"Linger={linger}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
