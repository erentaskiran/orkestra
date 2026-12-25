"""Shared helpers for the ork loop test doubles in cli/tests/bin.

Units run under `env -i`, so every double finds its configuration and its log through
$HOME/.fake/ (clock, claude.json, units.json, slices.json, linger, log/<name>.jsonl)."""
import contextlib, fcntl, json, os, select, signal, sys, time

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


def wait_child(p):
    """Wait for the end of the child `p`, but at most POLL seconds, so that the caller sees a moved fake clock."""
    if not hasattr(os, "pidfd_open"):
        return time.sleep(POLL)
    fd = os.pidfd_open(p.pid)
    try:
        select.select([fd], [], [], POLL)
    finally:
        os.close(fd)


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


def read_records(p):
    """Parse the complete lines of a call log; an unterminated last line is still being written
    and is skipped. A complete line that is not JSON raises."""
    try:
        with open(p, "rb") as f:
            data = f.read()
    except FileNotFoundError:
        return []
    text = data[:data.rfind(b"\n") + 1].decode()
    return [json.loads(line) for line in text.split("\n") if line.strip()]


def read_log(name):
    return read_records(path(os.path.join("log", f"{name}.jsonl")))


def exec_env():
    """The environment this process was started with, before Python's locale coercion
    (PEP 538) added LC_CTYPE to os.environ. A double forked by orkfork has it in sys.start_env."""
    if hasattr(sys, "start_env"):
        return dict(sys.start_env)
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
    data = (json.dumps(entry) + "\n").encode()
    fd = os.open(path(os.path.join("log", f"{name}.jsonl")),
                 os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]
    finally:
        os.close(fd)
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
        out[int(n)] = (int(rest[1]), int(rest[2]), rest[0])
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
    """Kill group `pgid` and every descendant the way systemd kills a cgroup: first SIGSTOP every
    process (repeating until no new pid appears), then send `sig` to them all, so no parent runs
    between its child's death and its own. For a signal other than SIGKILL every stopped process
    then gets SIGCONT, so the pending signal is delivered (default action or handler) once nothing
    is stopped any more. Refuses pgid <= 1 and the caller's own group."""
    if not isinstance(pgid, int) or pgid <= 1 or pgid == os.getpgid(0):
        return
    me = os.getpid()
    for _ in range(3):
        stopped = set()
        for _ in range(50):
            new = tree(pgid) - {me} - stopped
            if not new:
                break
            for p in new:
                try:
                    os.kill(p, signal.SIGSTOP)
                except OSError:
                    pass
            stopped |= new
        if not stopped:
            return
        for p in stopped:
            try:
                os.kill(p, sig)
            except OSError:
                pass
        if sig not in (signal.SIGKILL, signal.SIGCONT):
            for p in stopped:
                try:
                    os.kill(p, signal.SIGCONT)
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
