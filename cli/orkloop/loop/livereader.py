"""The ork-read of this checkout: where it is, the rules it gets, its start, whether it works (the part `live` of
ork setup), the session file it is to read and the copy of one that --past names."""
import glob
import json
import os
import stat
import subprocess
import zlib

from . import snapshot, store
from ..state import core


FORMAT = 1
READERS = (("cli/bin/ork-read", "cli/bin/ork-read.rules.json"), ("blood/out/ork-read", "blood/rules.json"))
WHY = {"missing": "there is no ork-read: the archive of a release brings it, and in a checkout blood/build.sh builds it",
       "machine": "ork-read cannot be started on this machine",
       "version": "ork-read and its rules do not fit this ork",
       "silent": "ork-read gave no answer to the rules: this reader and these rules do not fit together"}


def reader():
    """(program, rules) of the reader of this checkout, None when there is none."""
    for program, rules in READERS:
        program, rules = os.path.join(core.CHECKOUT, program), os.path.join(core.CHECKOUT, rules)
        try:
            found = stat.S_ISREG(os.lstat(program).st_mode) and os.path.isfile(rules)
        except OSError:
            found = False
        if found:
            return program, rules
    return None


def rules_order(path, hidden):
    """(the order `rules` as a line, the checksum that hello has to name for it); ValueError or OSError."""
    with open(path, encoding="utf-8") as f:
        rules = json.load(f)
    if not isinstance(rules, dict) or not isinstance(rules.get("exact", []), list):
        raise ValueError("no rules")
    known = rules.get("exact", [])
    order = {"do": "rules", **rules, "exact": []}
    check = zlib.crc32(json.dumps(order, separators=(",", ":")).encode())
    order["exact"] = [*known, *hidden]
    return json.dumps(order, separators=(",", ":")).encode() + b"\n", check


def spawn(program, stderr):
    return subprocess.Popen([program, "follow"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=stderr,
                            env={"LANG": "C.UTF-8"})


def fits(line, check):
    """Whether line is the hello of a reader of this format with these rules."""
    try:
        e = json.loads(line)
        return e["k"] == "hello" and e["v"] == FORMAT and e["rules"] == check
    except (ValueError, KeyError, TypeError):
        return False


def state(prof, limit_s):
    """The part `live` of ork setup: the reader is started, gets the rules and is asked for its hello."""
    def no(why, told=None):
        return {"ok": False, "why": why, "text": WHY[told or why]}

    found = reader()
    if found is None:
        return no("missing")
    try:
        order, check = rules_order(found[1], snapshot.secrets(prof))
    except (OSError, ValueError):
        return no("version")
    try:
        p = spawn(found[0], subprocess.DEVNULL)
    except OSError:
        return no("machine")
    try:
        said = p.communicate(order, timeout=limit_s)[0].split(b"\n")
    except subprocess.TimeoutExpired:
        return no("version", "silent")
    finally:
        p.kill()
        p.wait()
        p.stdin.close()
        p.stdout.close()
    if len(said) < 2:
        return no("version", "silent")
    if not fits(said[0], check):
        return no("version")
    return {"ok": True, "why": None, "text": found[0]}


def session_file(u):
    if u["kind"] != "round" or not u["session"]:
        return None
    folder = os.path.abspath(os.path.join(store.loop_sess(), f"L{u['loop']}", f"u{u['seq']}"))
    name = glob.escape(f"{u['session']}.jsonl")
    found = sorted(glob.glob(os.path.join(glob.escape(folder), "projects", "*", name)))
    return found[0] if found else None


def mark_of(head):
    return zlib.crc32(head) if len(head) >= 256 else None


class Copy:
    """A session file in which each line that begins at one of `skip` is filled with letters that are no JSON. All
    places stay as they are, and the reader says of such a line only that it cannot read it."""

    def __init__(self, source, path, skip):
        self.source, self.path, self.skip = source, path, skip
        self.at, self.inode, self.head, self.ends = 0, None, b"", set()
        os.close(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))

    def update(self):
        """Take over the new whole lines of the source; a file that cannot be read now is tried again later."""
        try:
            fd = os.open(self.source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            return
        with open(fd, "rb") as f:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                return
            anew = (self.inode not in (None, st.st_ino) or st.st_size < self.at
                    or f.read(len(self.head)) != self.head)
            if anew:
                self.at, self.head, self.ends = 0, b"", set()
                os.truncate(self.path, 0)
            self.inode = st.st_ino
            f.seek(self.at)
            with open(self.path, "ab") as out:
                for line in f:
                    if not line.endswith(b"\n"):
                        break
                    start, self.at = self.at, self.at + len(line)
                    if len(self.head) < 256:
                        self.head = (self.head + line)[:256]
                    if start in self.skip:
                        self.ends.add(self.at)
                        line = b"x" * (len(line) - 1) + b"\n"
                    out.write(line)

    def mark(self, want):
        """The mark that the reader has to get for the mark `want` of the source."""
        with open(self.path, "rb") as f:
            mine = mark_of(f.read(256))
        return mine if want == mark_of(self.head) else want
