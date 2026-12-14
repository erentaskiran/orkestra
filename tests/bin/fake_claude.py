#!/usr/bin/env python3
"""A stand-in for the agent CLI (`claude -p ...`) in ork loop SIM tests.

Reads the prompt from stdin, takes the role from ork's header "RULES: orkestra-loop-v1 · ROLE <role> · ..." first
and from a "ROLE: <role>" line only when the prompt has no such header, logs
{argv, env, cwd, ts, session, role, prompt, skill, violations, call} to $HOME/.fake/log/claude.jsonl,
then plays step <call> of $HOME/.fake/claude.json {"scenario": {role: [step, ...]}, "strict": bool, "scrub": bool,
"inject": sh}.
A step: {"write": {path: text}, "sh": cmd, "sleep": s, "hang": true, "out": obj | text, "rc": n, "bypass": true,
"inject": sh}.
A prompt that is only "/<name>" with $CLAUDE_CONFIG_DIR/skills/<name>/SKILL.md present is expanded first, as the CLI
does for a user-invoked skill: the frontmatter is dropped, the role is read from the rest, and each line `!`cmd``
runs in order in the fake's cwd and env and is replaced by its stdout+stderr. With an "inject" sh wrapper (the
step's wins over the top-level one) the command runs as `/bin/sh -c <inject> sh <words of cmd>`, else as
`/bin/sh -c cmd`. A command that exits non-zero plays no step: the result is
`Shell command failed for pattern "!`cmd`": [stderr]\\n<output>` with num_turns 0 and no structured_output, exit 0.
The logged prompt is the expanded text and skill the raw SKILL.md text (None when no skill was expanded).
A --json-schema holding an `enum` with no values is rejected like claude 2.1.335 does (stderr error, exit 1, no
stdout) after the call is logged.
With "scrub": true in $HOME/.fake/claude.json (opt-in through the fake's own config; the ambient
CLAUDE_CODE_SUBPROCESS_ENV_SCRUB is never read) the fake emulates that env scrub: it ignores --permission-mode
(stderr "Permission mode forced to default"): an `sh` step runs only if the --settings file's permissions.allow has a Bash rule, a `write`
only if an Edit/Write allow rule (`Edit(//<abs>/**)`) covers the absolute path and no absolute deny rule does;
a step that is not allowed is skipped and listed in the dict result's permission_denials. "bypass": true
performs the step unchecked.
ORK_FAKE_CLAUDE_DELAY=<seconds> in a SIM test's environment (rounds run under --clearenv, so the Sim puts it
in $HOME/.fake/claude-delay.json) sleeps that long in real time before the call is logged, to reproduce a test
reading the call log too early; unset or 0 means no delay.
$HOME/.fake/claude-predelay.json (a number of seconds) sleeps that long in real time BEFORE the fake clock is
read for the start time, to reproduce a test moving the clock before this process started; absent or 0 means
no delay."""
import fnmatch, json, os, re, shlex, subprocess, sys, time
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


def empty_enum(node):
    if isinstance(node, dict):
        return node.get("enum") == [] or any(empty_enum(v) for v in node.values())
    if isinstance(node, list):
        return any(empty_enum(v) for v in node)
    return False


def rules(settings, kind):
    perms = settings.get("permissions") if isinstance(settings, dict) else None
    found = perms.get(kind) if isinstance(perms, dict) else None
    return [r for r in found if isinstance(r, str)] if isinstance(found, list) else []


def bash_allowed(settings):
    allow = [r for r in rules(settings, "allow") if r == "Bash" or r.startswith("Bash(")]
    return bool(allow) and "Bash" not in rules(settings, "deny")


def path_matches(rule_list, path):
    for r in rule_list:
        m = re.fullmatch(r"(Edit|Write)\((.*)\)", r)
        if m and m.group(2).startswith("//") and fnmatch.fnmatchcase(path, m.group(2)[1:]):
            return True
    return False


def write_allowed(settings, path):
    return path_matches(rules(settings, "allow"), path) and not path_matches(rules(settings, "deny"), path)


def skill_of(prompt):
    m = re.fullmatch(r"/([\w.-]+)", prompt.strip())
    if not m:
        return None, prompt
    try:
        with open(os.path.join(os.environ.get("CLAUDE_CONFIG_DIR", ""), "skills", m.group(1), "SKILL.md")) as f:
            skill = f.read()
    except OSError:
        return None, prompt
    body = skill
    if body.startswith("---\n"):
        end = body.find("\n---\n", 3)
        if end >= 0:
            body = body[end + 5:]
    return skill, body


def expand(body, inject):
    lines = []
    for ln in body.split("\n"):
        m = re.fullmatch(r"!`(.*)`", ln)
        if not m:
            lines.append(ln)
            continue
        cmd = m.group(1)
        argv = ["/bin/sh", "-c", inject, "sh", *shlex.split(cmd)] if inject else ["/bin/sh", "-c", cmd]
        p = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           text=True)
        if p.returncode != 0:
            return "\n".join(lines), f'Shell command failed for pattern "!`{cmd}`": [stderr]\n{p.stdout}'
        lines.append(p.stdout.rstrip("\n"))
    return "\n".join(lines), None


def main(a):
    predelay = float(fakelib.load("claude-predelay.json", 0) or 0)
    if predelay > 0:
        time.sleep(predelay)
    start = fakelib.now()
    prompt = sys.stdin.read() if sys.stdin else ""
    skill, body = skill_of(prompt)
    m = re.search(r"· ROLE ([\w-]+) ·", body) or re.search(r"(?m)^ROLE:\s*([\w-]+)", body)
    role = m.group(1) if m else None
    session = opt(a, "--session-id")
    cfg = fakelib.load("claude.json")
    strict = cfg.get("strict", True)
    delay = float(fakelib.load("claude-delay.json", 0) or 0)
    if delay > 0:
        time.sleep(delay)
    failed = None
    with fakelib.lock("claude-calls"):
        call = sum(1 for c in fakelib.read_log("claude") if c.get("role") == role)
        steps = cfg.get("scenario", {}).get(role, [])
        step = steps[call] if call < len(steps) else {}
        if skill is not None:
            prompt, failed = expand(body, step.get("inject", cfg.get("inject")))
        fakelib.log("claude", ts=start, session=session, role=role, prompt=prompt, skill=skill,
                    violations=violations(a) if strict else [], call=call)
    try:
        schema = json.loads(opt(a, "--json-schema"))
    except (TypeError, ValueError):
        schema = None
    if empty_enum(schema):
        sys.stderr.write("Error: --json-schema is not a valid JSON Schema: data/properties/notes/items/properties/"
                         "section/enum must NOT have fewer than 1 items\n")
        return 1
    if failed is not None:
        sys.stdout.write(json.dumps({"type": "result", "subtype": "success", "is_error": False, "num_turns": 0,
                                     "total_cost_usd": 0, "usage": {"input_tokens": 0, "output_tokens": 0},
                                     "session_id": session, "result": failed}))
        sys.stdout.flush()
        return 0
    scrub = cfg.get("scrub") is True
    settings = {}
    if scrub:
        sys.stderr.write("Permission mode forced to default\n")
        try:
            with open(opt(a, "--settings")) as f:
                settings = json.load(f)
        except (TypeError, OSError, ValueError):
            settings = {}
    denials = []
    check = scrub and not step.get("bypass")
    for p, text in step.get("write", {}).items():
        p = os.path.join(os.getcwd(), p)
        if check and not write_allowed(settings, p):
            denials.append({"tool_name": "Write", "tool_input": {"file_path": p}})
            continue
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w") as f:
            f.write(text)
    if "sh" in step:
        if check and not bash_allowed(settings):
            denials.append({"tool_name": "Bash", "tool_input": {"command": step["sh"]}})
        else:
            subprocess.run(["/bin/sh", "-c", step["sh"]], stdout=sys.stderr)
    if "sleep" in step:
        fakelib.sleep(step["sleep"], start)
    while step.get("hang"):
        time.sleep(1)
    out = step.get("out", {"type": "result", "subtype": "success", "is_error": False,
                           "structured_output": {}, "total_cost_usd": 0.0,
                           "usage": {"input_tokens": 0, "output_tokens": 0}, "session_id": session})
    if denials and isinstance(out, dict):
        out = dict(out, permission_denials=list(out.get("permission_denials") or []) + denials)
    sys.stdout.write(out if isinstance(out, str) else json.dumps(out))
    sys.stdout.flush()
    return step.get("rc", 0)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
