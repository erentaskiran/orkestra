"""Shared helpers for the ork loop test doubles in tests/bin.

Units run under `env -i`, so every double finds its configuration and its log through
$HOME/.fake/ (clock, claude.json, units.json, slices.json, linger, log/<name>.jsonl)."""
import contextlib, fcntl, json, os, signal, sys, time

POLL = 0.02


def fake_dir():
    return os.path.join(os.environ.get("HOME") or os.path.expanduser("~"), ".fake")


def path(name):
    return os.path.join(fake_dir(), name)


def now():
    """Epoch seconds from $HOME/.fake/clock, or the real time when the file is absent."""
    for _ in range(50):
        try:
            with open(path("clock")) as f:
                return float(f.read().strip())
        except FileNotFoundError:
            return time.time()
        except ValueError:
            time.sleep(POLL)
    return time.time()


def sleep(seconds, start=None):
    """Wait until `start` (default: now) + `seconds` on the fake clock when present, else in real
    time; polls, never spins."""
    end = (now() if start is None else start) + seconds
    while now() < end:
        time.sleep(POLL)


def write_text(p, text):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = f"{p}.{os.getpid()}.tmp"
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, p)


def load(name, default=None):
    try:
        with open(path(name)) as f:
            return json.load(f)
    except FileNotFoundError:
        return {} if default is None else default


def save(name, data):
    write_text(path(name), json.dumps(data, indent=1))


@contextlib.contextmanager
def lock(name):
    os.makedirs(fake_dir(), exist_ok=True)
    with open(path(f".{name}.lock"), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


@contextlib.contextmanager
def state(name):
    """Load a JSON state file under an exclusive lock; the yielded dict is saved on exit."""
    with lock(name):
        data = load(name)
        yield data
        save(name, data)


def read_log(name):
    try:
        with open(path(os.path.join("log", f"{name}.jsonl"))) as f:
            return [json.loads(line) for line in f if line.strip()]
    except FileNotFoundError:
        return []


def exec_env():
    """The environment this process was started with, before Python's locale coercion
    (PEP 538) added LC_CTYPE to os.environ."""
    try:
        with open("/proc/self/environ", "rb") as f:
            raw = f.read()
    except OSError:
        return dict(os.environ)
    return dict(x.split("=", 1) for x in os.fsdecode(raw).split("\0") if "=" in x)


def log(name, **extra):
    """Append one call record to $HOME/.fake/log/<name>.jsonl."""
    entry = {"argv": sys.argv[1:], "env": exec_env(), "cwd": os.getcwd(), "ts": now()}
    entry.update(extra)
    os.makedirs(path("log"), exist_ok=True)
    with open(path(os.path.join("log", f"{name}.jsonl")), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write(json.dumps(entry) + "\n")
    return entry


def _procs():
    out = {}
    for n in os.listdir("/proc"):
        if not n.isdigit():
            continue
        try:
            with open(f"/proc/{n}/stat") as f:
                s = f.read()
        except OSError:
            continue
        rest = s[s.rindex(")") + 2:].split()
        out[int(n)] = (int(rest[1]), int(rest[2]), rest[0])  # ppid, pgrp, state
    return out


def tree(pgid):
    """Live pids in process group `pgid` plus all their descendants (a stand-in for a cgroup)."""
    procs = _procs()
    pids = {p for p, (_, pg, st) in procs.items() if pg == pgid and st != "Z"}
    grew = True
    while grew:
        grew = False
        for p, (pp, _, st) in procs.items():
            if pp in pids and p not in pids and st != "Z":
                pids.add(p)
                grew = True
    return pids


def kill_tree(pgid, sig=signal.SIGKILL):
    """Kill group `pgid` and every descendant. Refuses pgid <= 1 and the caller's own group."""
    if not isinstance(pgid, int) or pgid <= 1 or pgid == os.getpgid(0):
        return
    for _ in range(3):
        pids = tree(pgid) - {os.getpid()}
        if not pids:
            return
        for p in pids:
            try:
                os.kill(p, sig)
            except OSError:
                pass
        time.sleep(POLL)


def parse_span(text, units):
    """'90', '90s', '1.5m' -> seconds, with `units` mapping suffix -> factor."""
    text = text.strip()
    for suffix in sorted(units, key=len, reverse=True):
        if suffix and text.endswith(suffix):
            return float(text[: -len(suffix)]) * units[suffix]
    return float(text)
