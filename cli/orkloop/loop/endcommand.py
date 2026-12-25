"""Ork loop end-command: ends the command that the agent of the running round waits for, with all processes below it,
and nothing else. The agent's session file says which calls have no result; its child processes say which of them run.
Whatever cannot be told for certain ends nothing."""
import collections
import contextlib
import datetime
import glob
import json
import os
import shlex
import signal
import stat
import time

from . import post, queue, snapshot, store
from ..round import dirs
from ..state import core, schema
from ..state.core import Failed, Refused


STOP_WAIT_S = 5
GONE_WAIT_S = 10
CLOCK_SLACK_S = 0.05
NOTE_MAX = 4000

Process = collections.namedtuple("Process", "pid parent ticks state threads")
Call = collections.namedtuple("Call", "command asked background answered")


def args_loop_end_command(ls):
    y = ls.add_parser("end-command", help="end the command that the agent of the running round waits for, and nothing"
                      " else; without --yes only show it")
    y.add_argument("loop", help="L<id>")
    y.add_argument("--yes", action="store_true", help="end it; without this nothing is changed")
    y.add_argument("--started", metavar="TIME", help="end it only when it started at TIME, as printed")
    y.set_defaults(f=cmd_loop_end_command)


def process(pid):
    try:
        with open(f"/proc/{pid}/stat", "rb") as f:
            fields = f.read().rpartition(b")")[2].split()
        return Process(pid, int(fields[1]), int(fields[19]), fields[0].decode(), int(fields[17]))
    except (OSError, ValueError, IndexError):
        return None


def processes():
    try:
        names = os.listdir("/proc")
    except OSError as e:
        raise Refused(f"/proc cannot be read ({e}); nothing is ended") from None
    found = (process(int(name)) for name in names if name.isdigit())
    return {p.pid: p for p in found if p}


def words(pid, name):
    try:
        with open(f"/proc/{pid}/{name}", "rb") as f:
            return f.read().decode("utf-8", "surrogateescape").split("\0")
    except OSError:
        return []


def below(table, root):
    """root and every process below it, parents before their children."""
    children = collections.defaultdict(list)
    for p in table.values():
        children[p.parent].append(p)
    found = [table[root]]
    for p in found:
        found.extend(children[p.pid])
    return found


def agents(table, session, token):
    """The processes of the round that have the session id as the value of an option and none such as a child. The
    wrapper and the sandbox above the agent have it too."""
    found = {}
    for p in table.values():
        argv = words(p.pid, "cmdline")
        given = any(option.startswith("--") and value == session for option, value in zip(argv, argv[1:]))
        if given and f"ORK_ROUND={token}" in words(p.pid, "environ"):
            found[p.pid] = p
    above = {p.parent for p in found.values()}
    return [p for pid, p in found.items() if pid not in above]


def calls(folder, session):
    """The Bash calls of the session: those without a result that the agent waits for, and those in the background."""
    paths = glob.glob(os.path.join(glob.escape(folder), "projects", "*", glob.escape(f"{session}.jsonl")))
    if len(paths) != 1:
        raise Refused(f"there is not exactly one session file of this round below {folder}; nothing is ended")
    asked, answered = {}, {}
    try:
        with open(paths[0], encoding="utf-8", opener=lambda p, flags: os.open(p, flags | os.O_NONBLOCK)) as f:
            if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
                raise ValueError("not a regular file")
            for text in f:
                if not text.endswith("\n"):
                    break
                line = json.loads(text)
                if line.get("type") not in ("assistant", "user"):
                    continue
                content = line["message"]["content"]
                for part in [] if isinstance(content, str) else content:
                    if part.get("type") == "tool_result":
                        answered[part["tool_use_id"]] = line.get("timestamp")
                    elif part.get("type") == "tool_use" and part["name"] == "Bash":
                        command = part["input"]["command"]
                        if not isinstance(command, str):
                            raise TypeError("a command that is no text")
                        asked[part["id"]] = (command, moment(line["timestamp"]),
                                             bool(part["input"].get("run_in_background")))
        found = [Call(*call, moment(answered[i]) if i in answered and call[2] else None)
                 for i, call in asked.items() if call[2] or i not in answered]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise Refused(f"the session file of this round cannot be read as expected ({type(e).__name__}); nothing is"
                      " ended") from None
    return [c for c in found if not c.background], [c for c in found if c.background]


def moment(text):
    at = datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
    if at.tzinfo is None:
        raise ValueError("a time without a zone")
    return at.timestamp()


def runs(argv, command):
    """Whether an argument holds the command as the agent CLI hands it to its shell."""
    needle = f"eval {shlex.quote(command)}"
    return any(part[:1] in ("", " ", "\n", "\t") for arg in argv for part in arg.split(needle)[1:])


def may_be(root, call, background):
    """Whether the process root can be the one of this open call: it started after the agent asked for it, and after
    every background call with the same text had its result, so it is none of those."""
    at = time.time() - time.clock_gettime(time.CLOCK_BOOTTIME) + root.ticks / os.sysconf("SC_CLK_TCK")
    return at >= call.asked - CLOCK_SLACK_S and all(
        b.answered is not None and at > b.answered for b in background if b.command == call.command)


def started_text(ticks):
    """The start of a process from the boot time of the kernel, so that each call prints the same."""
    try:
        with open("/proc/stat", encoding="ascii") as f:
            boot = next(int(line.split()[1]) for line in f if line.startswith("btime "))
    except (OSError, ValueError, StopIteration):
        raise Refused("/proc/stat does not say when this machine started; nothing is ended") from None
    seconds, rest = divmod(ticks, os.sysconf("SC_CLK_TCK"))
    at = datetime.datetime.fromtimestamp(boot + seconds, datetime.timezone.utc)
    return f"{at:%Y-%m-%dT%H:%M:%S}.{rest * 1000 // os.sysconf('SC_CLK_TCK'):03}Z"


def waited_for(ref, unit, folder):
    """(the root process of the command that the agent waits for, its command line)."""
    table = processes()
    found = agents(table, unit["session"], unit["token"])
    if not found and store.loop_read(unit["dir"], "rc") is not None:
        raise Refused(f"{ref}: no round is running; u{unit['seq']} has ended")
    if len(found) != 1:
        raise Refused(f"{ref}: cannot tell which process is the agent of u{unit['seq']} ({len(found)} fit); nothing"
                      " is ended")
    waiting, background = calls(folder, unit["session"])
    if not waiting:
        raise Refused(f"{ref}: the agent waits for no command; nothing is ended")
    children = [p for p in table.values() if p.parent == found[0].pid]
    matched = []
    for root in children:
        argvs = [words(p.pid, "cmdline") for p in below(table, root.pid)]
        fits = [c for c in waiting if any(runs(argv, c.command) for argv in argvs) and may_be(root, c, background)]
        if fits:
            matched.append((root, fits[0].command))
    if len(matched) > 1:
        raise Refused(f"{ref}: the agent runs more than one command at once ({len(matched)}), and ork cannot tell"
                      " which one is meant; nothing is ended")
    if not matched:
        if not children:
            raise Refused(f"{ref}: no command of the agent runs now; nothing is ended")
        raise Refused(f"{ref}: cannot tell for certain which processes belong to the command that the agent waits"
                      " for; nothing is ended")
    return matched[0]


def send(pids, sig):
    for pid in pids:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, sig)


def same(pid, ticks):
    p = process(pid)
    return p if p and p.ticks == ticks else None


def freeze(root, stopped):
    """Stop root and all below it, so that none of them goes on when another one dies, such as a shell with the rest
    of its line. stopped gets pid: (start, depth) of each."""
    deadline = time.monotonic() + STOP_WAIT_S
    while True:
        table = processes()
        if root.pid not in table or table[root.pid].ticks != root.ticks:
            raise Refused("the command has ended by itself; nothing is ended")
        tree, depth, new, moving = below(table, root.pid), {}, False, False
        for p in tree:
            depth[p.pid] = depth.get(p.parent, -1) + 1
            if p.pid not in stopped:
                try:
                    send([p.pid], signal.SIGSTOP)
                except PermissionError:
                    raise Refused(f"ork may not signal process {p.pid} of the command; nothing is ended") from None
                stopped[p.pid] = (p.ticks, depth[p.pid])
                new = True
            moving = moving or p.state not in "TtZX"
        if not new and not moving or time.monotonic() >= deadline:
            return
        time.sleep(0.01)


def end(root):
    """SIGKILL to root and all below it, the deepest first; the pids that still run when the wait is over."""
    stopped = {}
    try:
        freeze(root, stopped)
        for pid in sorted(stopped, key=lambda pid: stopped[pid][1], reverse=True):
            if same(pid, stopped[pid][0]):
                send([pid], signal.SIGKILL)
    except BaseException:
        send([pid for pid, (ticks, _) in stopped.items() if same(pid, ticks)], signal.SIGCONT)
        raise
    deadline = time.monotonic() + GONE_WAIT_S
    while True:
        left = [p.pid for p in (same(pid, ticks) for pid, (ticks, _) in stopped.items())
                if p and (p.state not in "ZX" or p.threads > 1)]
        if not left or time.monotonic() >= deadline:
            return left
        time.sleep(0.02)


def printable(text):
    return "".join(c if c.isprintable() or c in "\n\t" else repr(c)[1:-1] for c in text)


def cmd_loop_end_command(a):
    with core.locked(), contextlib.closing(schema.db()) as c:
        loop = queue.get_loop(c, a.loop)
        lid, ref, job = loop["id"], f"L{loop['id']}", loop["job"]
        units = c.execute("SELECT * FROM loop_units WHERE loop=? AND outcome IS NULL AND unit IS NOT NULL",
                          (lid,)).fetchall()
        prof = {k: str(v) for k, v in store.loop_profile(c).items() if v is not None}
    if any(u["kind"] == "step" for u in units):
        raise Refused(f"{ref}: a step is running in place of a round; nothing is ended")
    if not units:
        raise Refused(f"{ref}: no round is running")
    if len(units) > 1:
        raise Refused(f"{ref}: more than one round is open; nothing is ended")
    unit = units[0]
    root, command = waited_for(ref, unit, dirs.loop_unit_paths(lid, unit["seq"])[1])
    command = snapshot.hide_text(command, snapshot.secrets(prof))
    started = started_text(root.ticks)
    shown = f"started {started}\n{printable(command)}"
    if a.started is not None and a.started != started:
        raise Refused(f"{ref}: the command that runs now did not start at the given time; nothing is ended.\n{shown}")
    if not a.yes:
        print(f"{ref}: the agent of u{unit['seq']} waits for this command, {shown}\nNothing is changed. To end it:"
              f" ork loop end-command {ref} --started {started} --yes")
        return
    left = end(root)
    if left:
        raise Failed(f"{ref}: signals were sent, but the command still runs (processes {', '.join(map(str, left))})")
    note = json.dumps(command if len(command) <= NOTE_MAX else command[:NOTE_MAX] + " [cut]")
    with core.locked(), contextlib.closing(schema.db()) as c:
        post.dossier_add(c, lid, "Rounds", "ork", f"u{unit['seq']} {unit['role']}: a person ended a command that the"
                         f" agent waited for, started {started}; its command line as a JSON string: {note}", unit=unit["id"])
        core.event(c, job, ref, "command-ended", f"u{unit['seq']}, started {started}: {note}")
        c.commit()
    print(f"{ref}: ended the command, {shown}")
