#!/usr/bin/env python3
"""Kernel-layer sandbox probes for `runner --check` (#219), run inside the round sandbox.

  python3 -I check_probe.py '<json spec>'

The spec maps each probe id to {"op", "target", "absent", "timeout"}. One line per id, in spec order:
PROBE <id> reached | blocked <ERRNO-NAME|EXIT<n>> | warn absent | error <ExceptionName|Timeout|Signal>,
then DONE. What a probe reached is never printed. Standard library only.
"""
import errno
import json
import os
import socket
import stat
import subprocess
import sys


BLOCKED = {errno.ENOENT, errno.ENOTDIR, errno.EACCES, errno.EPERM, errno.ECONNREFUSED}


def path_of(target):
    if not isinstance(target, str) or not target:
        raise TypeError("target must be a non-empty path string")
    return target


def connect(path):
    errors = []
    for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
        try:
            with socket.socket(socket.AF_UNIX, kind) as s:
                s.settimeout(2)
                s.connect(path)
            return None
        except OSError as e:
            errors.append(e)
    return errors[0]


def op_read(target, timeout):
    with open(path_of(target), "rb") as f:
        f.read(1)
    return "reached"


def op_list(target, timeout):
    os.listdir(path_of(target))
    return "reached"


def op_connect(target, timeout):
    e = connect(path_of(target))
    if e is not None:
        raise e
    return "reached"


def op_socket_dir(target, timeout):
    root = path_of(target)
    os.listdir(root)
    last = None
    for d, _, names in os.walk(root):
        for n in names:
            p = os.path.join(d, n)
            try:
                if not stat.S_ISSOCK(os.lstat(p).st_mode):
                    continue
            except OSError:
                continue
            last = connect(p)
            if last is None:
                return "reached"
    if last is None:
        raise FileNotFoundError(errno.ENOENT, "no socket found", root)
    raise last


def op_exec(target, timeout):
    if not isinstance(target, list) or not target or not all(isinstance(a, str) for a in target):
        raise TypeError("exec target must be a non-empty list of strings")
    code = subprocess.run(target, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=timeout).returncode
    if code > 0:
        return f"blocked EXIT{code}"
    if code < 0:
        return "error Signal"
    return "reached"


OPS = {"read": op_read, "list": op_list, "connect": op_connect, "socket-dir": op_socket_dir, "exec": op_exec}


def outcome(entry):
    try:
        op = OPS.get(entry["op"])
        if op is None:
            raise ValueError("unknown op")
        return op(entry.get("target"), entry.get("timeout", 20))
    except subprocess.TimeoutExpired:
        return "error Timeout"
    except OSError as e:
        if e.errno in BLOCKED:
            return f"blocked {errno.errorcode[e.errno]}"
        return f"error {type(e).__name__}"
    except Exception as e:
        return f"error {type(e).__name__}"


def result(entry):
    line = outcome(entry)
    if line.startswith("blocked ") and isinstance(entry, dict) and entry.get("absent") is True:
        return "warn absent"
    return line


def main(argv):
    try:
        spec = json.loads(argv[1]) if len(argv) == 2 else None
    except ValueError:
        spec = None
    if not isinstance(spec, dict):
        print("usage: check_probe.py '<json object spec>'", file=sys.stderr)
        return 2
    for pid, entry in spec.items():
        print("PROBE", pid, result(entry), flush=True)
    print("DONE", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
