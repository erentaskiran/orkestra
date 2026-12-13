#!/usr/bin/env python3
"""Ruff ratchet: reads a ruff JSON report on stdin and compares it with a stored baseline.
Usage: python3 scripts/ratchet.py MODE BASELINE [ROOT] < report.json   (MODE: init, check, shrink)
Keys are <path>::<code>::<symbol>; counts and measured values may only go down."""
import ast
import json
import re
import sys

MODES = ("init", "check", "shrink")
MAX_LINES = 40
MEASURE = re.compile(r"\((\d+) > \d+\)")
QUOTED = re.compile(r"`([^`]*)`")
SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


class Usage(Exception):
    pass


def read_text(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        raise Usage(f"cannot read {path}") from e


def parse_json(text, what):
    try:
        return json.loads(text)
    except ValueError as e:
        raise Usage(f"{what} is not JSON") from e


def int_map(obj):
    return isinstance(obj, dict) and all(isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool) for k, v in obj.items())


def load_baseline(path):
    text = read_text(path)
    if text is None:
        return {"counts": {}, "values": {}}
    data = parse_json(text, "baseline")
    if not isinstance(data, dict) or not int_map(data.get("counts")) or not int_map(data.get("values")):
        raise Usage("baseline needs a counts object and a values object")
    return {"counts": data["counts"], "values": data["values"]}


def write_baseline(path, counts, values):
    text = json.dumps({"counts": counts, "values": values}, indent=1, sort_keys=True) + "\n"
    try:
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
    except OSError as e:
        raise Usage(f"cannot write {path}") from e


def valid_finding(f):
    if not isinstance(f, dict):
        return False
    if not all(isinstance(f.get(k), str) for k in ("filename", "code", "message")):
        return False
    loc = f.get("location")
    row = loc.get("row") if isinstance(loc, dict) else None
    return isinstance(row, int) and not isinstance(row, bool)


def load_report(text):
    data = parse_json(text, "report")
    if not isinstance(data, list):
        raise Usage("report is not a list")
    if not all(valid_finding(f) for f in data):
        raise Usage("finding without filename, code, message or location.row")
    return data


def load_scopes(filename):
    text = read_text_or_none(filename)
    if text is None:
        return []
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return []
    return [(n.lineno, n.end_lineno, n.name) for n in ast.walk(tree) if isinstance(n, SCOPES)]


def read_text_or_none(path):
    try:
        return read_text(path)
    except Usage:
        return None


def symbol_of(finding, cache):
    quoted = QUOTED.search(finding["message"])
    if quoted:
        return quoted.group(1)
    name = finding["filename"]
    if name not in cache:
        cache[name] = load_scopes(name)
    row = finding["location"]["row"]
    inside = [s for s in cache[name] if s[0] <= row <= s[1]]
    return max(inside)[2] if inside else ""


def key_of(finding, prefix, cache):
    path = finding["filename"]
    if prefix and path.startswith(prefix):
        path = path[len(prefix):]
    return f"{path}::{finding['code']}::{symbol_of(finding, cache)}"


def tally(report, root):
    prefix = root.rstrip("/") + "/" if root else ""
    cache = {}
    counts = {}
    values = {}
    for finding in report:
        key = key_of(finding, prefix, cache)
        counts[key] = counts.get(key, 0) + 1
        measure = MEASURE.search(finding["message"])
        if measure:
            values[key] = max(values.get(key, 0), int(measure.group(1)))
    return counts, values


def violations(counts, values, base):
    lines = []
    for key in sorted(counts):
        allowed = base["counts"].get(key, 0)
        floor = base["values"].get(key, 0)
        if counts[key] > allowed:
            lines.append(f"RATCHET {key}: {counts[key]} finding(s), baseline {allowed}")
        elif key in values and values[key] > floor:
            lines.append(f"RATCHET {key}: measured {values[key]}, baseline {floor}")
    return lines


def run_check(counts, values, base):
    lines = violations(counts, values, base)
    for line in lines[:MAX_LINES]:
        print(line)
    if len(lines) > MAX_LINES:
        print(f"RATCHET ... {len(lines) - MAX_LINES} more")
    return 1 if lines else 0


def run_init(path, counts, values):
    write_baseline(path, counts, values)
    print(f"baseline: {sum(counts.values())} finding(s) in {len(counts)} key(s)")
    return 0


def run_shrink(path, counts, values, base):
    if violations(counts, values, base):
        print("refusing to shrink while the ratchet fails", file=sys.stderr)
        return 1
    kept_counts = {k: min(v, counts[k]) for k, v in base["counts"].items() if k in counts}
    kept_values = {k: min(v, values[k]) for k, v in base["values"].items() if k in values}
    write_baseline(path, kept_counts, kept_values)
    return 0


def run(argv):
    if len(argv) not in (3, 4) or argv[1] not in MODES:
        raise Usage("usage: ratchet.py init|check|shrink BASELINE [ROOT] < report.json")
    mode, path = argv[1], argv[2]
    root = argv[3] if len(argv) == 4 else ""
    base = None if mode == "init" else load_baseline(path)
    try:
        text = sys.stdin.read()
    except (OSError, ValueError) as e:
        raise Usage("cannot read stdin") from e
    counts, values = tally(load_report(text), root)
    if mode == "init":
        return run_init(path, counts, values)
    if mode == "check":
        return run_check(counts, values, base)
    return run_shrink(path, counts, values, base)


def main(argv):
    try:
        return run(argv)
    except Usage as e:
        print(f"ratchet: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
