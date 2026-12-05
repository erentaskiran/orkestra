#!/usr/bin/env python3
"""A stand-in for `systemd-run --user --scope` in ork loop SIM tests.

`--user --scope --slice=S --unit=U -p K=V ... [--setenv K=V] [--] cmd...`: logs the call to
$HOME/.fake/log/systemd_run.jsonl, marks U active in $HOME/.fake/units.json with the pgid of
cmd (started in a new session) and blocks until cmd exits. RuntimeMaxSec=N on the fake clock:
kills the scope, records Result=timeout, exits 1. Success removes U; a non-zero exit records
ActiveState=failed, Result=exit-code. Exits with cmd's code."""
import os, subprocess, sys, time
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fakelib

SPAN = {"us": 1e-6, "ms": 1e-3, "s": 1, "sec": 1, "m": 60, "min": 60, "h": 3600, "d": 86400}
WITH_VALUE = {"--slice": "slice", "--unit": "unit", "-u": "unit", "-p": "property",
              "--property": "property", "--setenv": "setenv", "-E": "setenv",
              "--description": None, "--uid": None, "--gid": None, "--nice": None,
              "--working-directory": None, "--machine": None, "--host": None, "-H": None, "-M": None}


def parse(a):
    o = {"slice": None, "unit": None, "property": {}, "setenv": {}}
    i = 0
    while i < len(a):
        x = a[i]
        if x == "--":
            return o, a[i + 1:]
        if not x.startswith("-"):
            return o, a[i:]
        name, eq, val = x.partition("=")
        if name in WITH_VALUE:
            if not eq:
                i += 1
                val = a[i] if i < len(a) else ""
            key = WITH_VALUE[name]
            if key in ("property", "setenv"):
                k, _, v = val.partition("=")
                o[key][k] = v
            elif key:
                o[key] = val
        i += 1
    return o, []


def main(a):
    start = fakelib.now()  # before anything a test can observe, so an advance is never missed
    o, cmd = parse(a)
    unit = o["unit"] or f"run-u{os.getpid()}.scope"
    fakelib.log("systemd_run", ts=start, unit=unit, slice=o["slice"], properties=o["property"],
                setenv=o["setenv"], command=cmd)
    if not cmd:
        print("systemd-run: command line to execute required", file=sys.stderr)
        return 1
    env = dict(os.environ, **o["setenv"])
    try:
        p = subprocess.Popen(cmd, env=env, start_new_session=True)
    except OSError as e:
        print(f"systemd-run: {e}", file=sys.stderr)
        return 1
    props = dict(o["property"])
    if o["slice"]:
        props["Slice"] = o["slice"]
    with fakelib.state("units.json") as units:
        units[unit] = {"ActiveState": "active", "Result": "success", "pgid": p.pid, "props": props}
    limit = o["property"].get("RuntimeMaxSec")
    limit = fakelib.parse_span(limit, SPAN) if limit and limit != "infinity" else None
    while p.poll() is None:
        if limit is not None and fakelib.now() >= start + limit:
            fakelib.kill_tree(p.pid)
            p.wait()
            with fakelib.state("units.json") as units:
                units.setdefault(unit, {"pgid": p.pid, "props": props}).update(
                    ActiveState="failed", Result="timeout")
            print(f"systemd-run: {unit} reached RuntimeMaxSec", file=sys.stderr)
            return 1
        time.sleep(fakelib.POLL)
    rc = p.returncode
    with fakelib.state("units.json") as units:
        e = units.get(unit)
        if e and e.get("ActiveState") == "active":  # `systemctl stop` already recorded its own end
            if rc == 0:
                del units[unit]
            else:
                e.update(ActiveState="failed", Result="exit-code")
    return rc if rc >= 0 else 128 - rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
