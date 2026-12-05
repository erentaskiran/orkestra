#!/usr/bin/env python3
"""A stand-in for coreutils `timeout [--kill-after=D] [-s SIG] DURATION cmd...` in ork loop SIM
tests, on the fake clock ($HOME/.fake/clock) when present, else real time. On expiry it sends SIG
to the command's process group and descendants and exits 124 (137 when --kill-after had to
send KILL); otherwise it exits with the command's code. Calls are logged to
$HOME/.fake/log/timeout.jsonl."""
import os, signal, subprocess, sys, time
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fakelib

SPAN = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def signum(name):
    if name.isdigit():
        return int(name)
    name = name.upper()
    return int(signal.Signals[name if name.startswith("SIG") else "SIG" + name])


def parse(a):
    o = {"kill_after": None, "signal": signal.SIGTERM, "preserve": False}
    i = 0
    while i < len(a):
        x = a[i]
        if x == "--":
            i += 1
            break
        if not x.startswith("-") or x == "-":
            break
        name, eq, val = x.partition("=")
        if name in ("-k", "--kill-after", "-s", "--signal") and not eq:
            i += 1
            val = a[i]
        elif name.startswith("-k") and len(name) > 2 and not name.startswith("--"):
            name, val = "-k", name[2:]
        elif name.startswith("-s") and len(name) > 2 and not name.startswith("--"):
            name, val = "-s", name[2:]
        if name in ("-k", "--kill-after"):
            o["kill_after"] = fakelib.parse_span(val, SPAN)
        elif name in ("-s", "--signal"):
            o["signal"] = signum(val)
        elif name == "--preserve-status":
            o["preserve"] = True
        i += 1
    return o, a[i:]


def main(a):
    start = fakelib.now()  # before anything a test can observe, so an advance is never missed
    try:
        o, rest = parse(a)
        duration, cmd = fakelib.parse_span(rest[0], SPAN), rest[1:]
    except (IndexError, KeyError, ValueError):
        print("timeout: usage: timeout [OPTION] DURATION COMMAND [ARG]...", file=sys.stderr)
        return 125
    fakelib.log("timeout", ts=start, duration=duration, kill_after=o["kill_after"], signal=o["signal"],
                command=cmd)
    if not cmd:
        print("timeout: missing command", file=sys.stderr)
        return 125
    try:
        p = subprocess.Popen(cmd, env=fakelib.exec_env(), start_new_session=True)
    except FileNotFoundError:
        return 127
    except PermissionError:
        return 126
    deadline = start + duration if duration > 0 else None
    expired = killed = False
    while p.poll() is None:
        t = fakelib.now()
        if deadline is not None and not expired and t >= deadline:
            expired = True
            fakelib.kill_tree(p.pid, o["signal"])
        elif expired and not killed and o["kill_after"] is not None and t >= deadline + o["kill_after"]:
            killed = True
            fakelib.kill_tree(p.pid, signal.SIGKILL)
        time.sleep(fakelib.POLL)
    rc = p.returncode if p.returncode >= 0 else 128 - p.returncode
    if killed:
        return 137
    if expired and not o["preserve"]:
        return 124
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
