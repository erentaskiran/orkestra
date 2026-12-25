"""Damage of ork.db: integrity check and full read."""
import errno
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.parse

from . import core
from ..sandbox import probe
from .core import Damaged, Failed


NAME = re.compile(r"ork-\d{4}-\d{2}-\d{2}\.db")
SQLITE_IOERR = 10
READ_ALL = """
import sys
try:
    with open(sys.argv[1], "rb") as f:
        while f.read(1 << 20):
            pass
except OSError as e:
    sys.exit(e.errno)
"""


def refuse_damaged():
    """Raise Failed when the integrity check of STATE/ork.db fails or cannot run, as Damaged only when the damage is
    confirmed: a first check reports it, ork.db and its -wal can be read completely, and a second check reports it
    again. A database of 0 bytes or 1 byte counts as empty, as it does for SQLite, and is Damaged when a daily copy
    exists and it is still empty a second later. No database file yet is not damage; a broken link stops the
    check."""
    path = os.path.abspath(os.path.join(core.STATE, "ork.db"))
    if not os.path.lexists(path):
        return
    if is_empty(path) and has_daily_copy():
        time.sleep(1)
        if is_empty(path):
            raise Damaged(f"runner-check-failed: {path} is empty although a daily copy exists;"
                          " the runner does not start")
    found = integrity(path)
    if isinstance(found, Damaged):
        for name in (path, path + "-wal"):
            try:
                read_all(name)
            except OSError as e:
                if isinstance(e, FileNotFoundError) and name != path:
                    continue
                raise Failed(f"runner-check-failed: {name} could not be read: {e}; the runner does not start") from None
        found = integrity(path) or Failed(
            f"runner-check-failed: the integrity check of {path} reported damage that was not found again after the"
            " file was read; the runner does not start")
    if found:
        raise found


def is_empty(path):
    try:
        return os.stat(path).st_size <= 1
    except OSError:
        return False


def has_daily_copy():
    try:
        names = os.listdir(os.path.join(core.STATE, "backup"))
    except OSError:
        return False
    return any(NAME.fullmatch(n) for n in names)


def read_all(path):
    """Read the whole file and raise OSError when that fails. A child process reads it: closing any descriptor of a
    database file drops the POSIX locks SQLite holds on it in the closing process."""
    p = subprocess.run([sys.executable, "-I", "-S", "-c", READ_ALL, path], capture_output=True)
    if p.returncode < 0:
        raise OSError(errno.EIO, f"the reading process was killed by signal {-p.returncode}", path)
    if p.returncode:
        raise OSError(p.returncode, os.strerror(p.returncode), path)


def integrity(path):
    """One integrity check of the database at path, through a read-only connection, so it writes nothing to it.
    Returns None when it passes, else the exception to raise: Damaged when SQLite reports damage (an answer that is
    not only about pages it could not read, an error of exactly the class DatabaseError, a DataError, an
    OperationalError for an unsupported file format or with "Could not decode to UTF-8", or a message that cannot be
    decoded because it quotes a damaged name), Failed otherwise."""
    try:
        c = sqlite3.connect("file:" + urllib.parse.quote(path) + "?mode=ro", uri=True, timeout=60)
        try:
            rows = c.execute("PRAGMA integrity_check(1)").fetchall()
        finally:
            c.close()
    except (sqlite3.Error, UnicodeDecodeError) as e:
        damaged = (type(e) is sqlite3.DatabaseError or isinstance(e, (UnicodeDecodeError, sqlite3.DataError))
                   or isinstance(e, sqlite3.OperationalError)
                   and any(text in str(e) for text in ("unsupported file format", "Could not decode to UTF-8")))
        kind = Damaged if damaged else Failed
        return kind(f"runner-check-failed: the integrity check of {path} could not run: {type(e).__name__}: {e};"
                    " the runner does not start")
    if rows == [("ok",)]:
        return None
    lines = [ln for row in rows for ln in str(row[0]).splitlines() if ln.strip()]
    kind = Failed if only_read_errors(lines) else Damaged
    text = "; ".join(lines)
    return kind(f"runner-check-failed: the integrity check of {path} failed: {text[:probe.ERR_TAIL_CHARS]};"
                " the runner does not start")


def only_read_errors(lines):
    """True when every problem an integrity check names is a page it could not read (SQLITE_IOERR, extended codes
    included): the file may be healthy."""
    codes = [re.search(r"error code=([0-9]+)$", ln) for ln in lines if not ln.startswith("*** in database ")]
    return bool(codes) and all(m and int(m.group(1)) & 255 == SQLITE_IOERR for m in codes)


def stop_if_damaged(e):
    """For an error the running runner met: when its class is exactly sqlite3.DatabaseError, repeat the integrity
    check and raise Damaged when it confirms the damage. A check that cannot tell is printed."""
    if type(e) is not sqlite3.DatabaseError:
        return
    try:
        refuse_damaged()
    except Damaged:
        raise
    except Failed as other:
        print(other, file=sys.stderr)
