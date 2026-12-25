#!/usr/bin/env python3
"""A stand-in for `loginctl show-user [user] -p Linger [--value]` and `loginctl [--no-ask-password] enable-linger
<user>` in ork loop SIM tests. Linger comes from $HOME/.fake/linger ("yes" or "no"; absent means "yes").
enable-linger writes "yes" there, and is refused while $HOME/.fake/linger-refused exists. Calls are logged to
$HOME/.fake/log/loginctl.jsonl."""
import os, sys
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fakelib


def main(a):
    fakelib.log("loginctl")
    if "enable-linger" in a:
        if os.path.exists(fakelib.path("linger-refused")):
            print("Could not enable linger: Interactive authentication required.", file=sys.stderr)
            return 1
        fakelib.write_text(fakelib.path("linger"), "yes")
        return 0
    if "show-user" not in a:
        print("fake loginctl: only show-user and enable-linger are supported", file=sys.stderr)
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
