#!/usr/bin/env python3
"""A stand-in for the agent CLI (`claude -p ...`) in ork loop SIM tests.

Reads the prompt from stdin, takes the role from its "ROLE: <role>" line or from ork's header
"RULES: orkestra-loop-v1 · ROLE <role> · ...", logs
{argv, env, cwd, ts, session, role, prompt, violations, call} to $HOME/.fake/log/claude.jsonl,
then plays step <call> of $HOME/.fake/claude.json {"scenario": {role: [step, ...]}, "strict": bool}.
A step: {"write": {path: text}, "sh": cmd, "sleep": s, "hang": true, "out": obj | text, "rc": n}.
ORK_FAKE_CLAUDE_DELAY=<seconds> in a SIM test's environment (rounds run under --clearenv, so the Sim puts it
in $HOME/.fake/claude-delay.json) sleeps that long in real time before the call is logged, to reproduce a test
reading the call log too early; unset or 0 means no delay.
$HOME/.fake/claude-predelay.json (a number of seconds) sleeps that long in real time BEFORE the fake clock is
read for the start time, to reproduce a test moving the clock before this process started; absent or 0 means
no delay."""
import json, os, re, subprocess, sys, time
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fakelib


def opt(a, name):
    for i, x in enumerate(a):
        if x == name:
            return a[i + 1] if i + 1 < len(a) else None
        if x.startswith(name + "="):
            return x[len(name) + 1:]
    return None


def has(a, name):
    return any(x == name or x.startswith(name + "=") for x in a)


def violations(a):
    v = []
    for flag in ("--resume", "--continue"):
        if has(a, flag):
            v.append(f"{flag} present")
    schema = opt(a, "--json-schema")
    try:
        ok = isinstance(json.loads(schema), dict) if schema is not None else False
    except ValueError:
        ok = False
    if not ok:
        v.append("--json-schema missing or not a JSON object")
    if opt(a, "--setting-sources") != "user":
        v.append("--setting-sources not user")
    settings = opt(a, "--settings")
    if not settings or not os.path.isfile(settings):
        v.append("--settings path missing")
    if not opt(a, "--permission-mode"):
        v.append("--permission-mode missing")
    if opt(a, "--output-format") != "json":
        v.append("--output-format not json")
    if not opt(a, "--session-id"):
        v.append("--session-id missing")
    return v


def main(a):
    predelay = float(fakelib.load("claude-predelay.json", 0) or 0)
    if predelay > 0:
        time.sleep(predelay)
    start = fakelib.now()
    prompt = sys.stdin.read() if sys.stdin else ""
    m = re.search(r"(?m)^ROLE:\s*([\w-]+)", prompt) or re.search(r"· ROLE ([\w-]+) ·", prompt)
    role = m.group(1) if m else None
    session = opt(a, "--session-id")
    cfg = fakelib.load("claude.json")
    strict = cfg.get("strict", True)
    delay = float(fakelib.load("claude-delay.json", 0) or 0)
    if delay > 0:
        time.sleep(delay)
    with fakelib.lock("claude-calls"):
        call = sum(1 for c in fakelib.read_log("claude") if c.get("role") == role)
        fakelib.log("claude", ts=start, session=session, role=role, prompt=prompt,
                    violations=violations(a) if strict else [], call=call)
    steps = cfg.get("scenario", {}).get(role, [])
    step = steps[call] if call < len(steps) else {}
    for p, text in step.get("write", {}).items():
        p = os.path.join(os.getcwd(), p)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)
    if "sh" in step:
        subprocess.run(["/bin/sh", "-c", step["sh"]], stdout=sys.stderr)
    if "sleep" in step:
        fakelib.sleep(step["sleep"], start)
    while step.get("hang"):
        time.sleep(1)
    out = step.get("out", {"type": "result", "subtype": "success", "is_error": False,
                           "structured_output": {}, "total_cost_usd": 0.0,
                           "usage": {"input_tokens": 0, "output_tokens": 0}, "session_id": session})
    sys.stdout.write(out if isinstance(out, str) else json.dumps(out))
    sys.stdout.flush()
    return step.get("rc", 0)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
