"""ork token: takes the agent token on stdin, tries it with one short answer of Claude and only then stores it.

The token stands only in memory, in the environment of the one claude child and in the token file. No message here is
built from an exception's text, and a text of claude is shown only after the token in it is replaced."""
import argparse
import getpass
import json
import os
import resource
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import types
import uuid

from . import collect, launch
from ..state import core, integrity, profile, schema
from ..state.config import loop_config
from ..state.core import Failed, Refused, Usage


DEFAULT = "~/.config/orkestra/claude.token"
SETTING = "loop.auth_token_file"
INPUT_MAX = 10_000
LIMIT_S = 90
SHOWN_MAX = 300
PR_SET_DUMPABLE = 4
PROMPT = "Agent token (paste it on one line, it is not shown): "
ASK = "Answer with ok set to true."
ANSWER = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"],
          "additionalProperties": False}
AGAIN = "nothing was changed, try again"


def no_core_dumps():
    """Bars this process from core dumps. The limit is inherited by the child; the dumpable flag also stops a crash
    handler behind a pipe in core_pattern, which may ignore the limit."""
    import ctypes
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        ctypes.CDLL(None).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0)
    except (OSError, AttributeError):
        pass


def read_token():
    """The token from stdin without any white space. Refused for what cannot be one; no message holds the input."""
    try:
        if sys.stdin is None:
            data = b""
        elif sys.stdin.isatty():
            data = getpass.getpass(PROMPT).encode("utf-8", "surrogateescape")
        else:
            data = sys.stdin.buffer.read(INPUT_MAX + 1) or b""
    except UnicodeError:
        raise Refused("the input is not visible ASCII, so it is no token") from None
    except (EOFError, OSError, ValueError):
        data = b""
    if len(data) > INPUT_MAX:
        raise Refused(f"the input has more than {INPUT_MAX} bytes, so it is no token")
    data = b"".join(data.split())
    if not data:
        raise Refused("no token on stdin")
    if not all(0x21 <= b <= 0x7e for b in data):
        raise Refused("the input is not visible ASCII, so it is no token")
    if data.startswith(b"sk-ant-api"):
        raise Refused("this is an API key, not an agent token; `claude setup-token` makes the token")
    return data.decode("ascii")


def settings():
    """The effective loop configuration of the profile; the connection is closed again before claude runs."""
    try:
        c = schema.db()
        try:
            return {key: value for key, (value, _) in loop_config(c, None, None).items()}
        finally:
            c.close()
    except (sqlite3.Error, OSError) as e:
        integrity.stop_if_damaged(e)
        raise Failed(f"ork.db in {core.STATE} cannot be read; {AGAIN}") from None


def resolved(path):
    """The file that path names, when a round accepts it, else None."""
    try:
        return launch.loop_auth_token_path({SETTING: path})
    except (Refused, OSError, ValueError):
        return None


def free(path):
    """Whether a token file can be put at path: a regular file or nothing is there."""
    return os.path.isfile(path) or not os.path.lexists(path)


def choose(setting):
    """(the file for the token, whether the setting must be changed to name it)."""
    named = resolved(setting)
    if named and os.path.isdir(os.path.dirname(named)) and free(named):
        return named, False
    path = resolved(DEFAULT)
    if path is None or not free(path) or (os.path.lexists(os.path.dirname(path))
                                          and not os.path.isdir(os.path.dirname(path))):
        raise Failed(f"{DEFAULT} cannot hold the token, because it leads out of ~/.config or something else than a "
                     "file or folder is in the way; nothing was changed")
    return path, True


def shown(text, token):
    """The last line of a text of claude without the token, then cut: a cut first would leave half a token."""
    return core.tail(str(text or "").replace(token, "<token>"), 1)[:SHOWN_MAX].strip()


def trial(cfg, token):
    """One short answer of Claude with this token. Returns when the token is to be kept; Refused when Claude refuses
    it, Failed when the trial says nothing about it."""
    try:
        scratch = tempfile.mkdtemp(prefix="ork-token-")
    except OSError:
        raise Failed(f"no folder for the trial can be made; {AGAIN}") from None
    try:
        path = os.path.join(scratch, "settings.json")
        try:
            with open(path, "w") as f:
                json.dump({}, f)
        except OSError:
            raise Failed(f"the folder for the trial cannot be written; {AGAIN}") from None
        argv = launch.round_argv(cfg, "contract", model="haiku", effort="low", session=str(uuid.uuid4()),
                                 settings=path, budget_usd="0.1", schema=ANSWER)
        env = {"HOME": os.path.expanduser("~"),
               "PATH": ":".join(os.path.expanduser(p) for p in cfg["loop.step_path"].split(":")),
               "LANG": "C.UTF-8", "TMPDIR": scratch, "CLAUDE_CONFIG_DIR": scratch, "CLAUDE_CODE_OAUTH_TOKEN": token}
        try:
            p = subprocess.run(argv, input=ASK, cwd=scratch, env=env, capture_output=True, encoding="utf-8",
                               errors="replace", timeout=LIMIT_S)
        except subprocess.TimeoutExpired:
            raise Failed(f"claude gave no answer in {LIMIT_S:g} s; {AGAIN}") from None
        except OSError:
            raise Failed(f"claude cannot be started from loop.step_path; {AGAIN}") from None
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
    outcome, result, detail = collect.classify_round(p.stdout, p.stderr, p.returncode)
    result = result or {}
    if outcome in ("ok", "budget-hit") or str(result.get("api_error_status")) == "429":
        return
    said = shown(result.get("result") or result.get("terminal_reason") or p.stderr, token)
    said = f" ({said})" if said else ""
    if detail.startswith(collect.TOKEN_REFUSED):
        raise Refused(f"Claude refuses this token{said}; nothing was changed")
    raise Failed(f"claude gave no good answer, exit {p.returncode}{said}; {AGAIN}")


def write(path, token):
    """Put the token into a new file of mode 0600 beside path and rename it over path. The rename is the one moment of
    change: a failure before it leaves the old file as it was and no file beside it."""
    folder = os.path.dirname(path)
    new = os.path.join(folder, f".token-{secrets.token_hex(8)}")
    try:
        if not os.path.isdir(folder):
            os.makedirs(folder, mode=0o700)
            os.chmod(folder, 0o700)
        fd = os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            try:
                os.fchmod(fd, 0o600)
                data = f"{token}\n".encode("ascii")
                while data:
                    data = data[os.write(fd, data):]
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(new, path)
        except BaseException:
            os.unlink(new)
            raise
    except OSError:
        raise Failed(f"the token file {path} cannot be written; {AGAIN}") from None


def complete(path, setting_needed):
    """What follows the rename: the folder is flushed, and the setting is set where it has to be."""
    step = "flushing its folder"
    try:
        fd = os.open(os.path.dirname(path), os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        if setting_needed:
            step = f"setting {SETTING}"
            profile.cmd_config_set(types.SimpleNamespace(key=SETTING, value=DEFAULT))
    except (sqlite3.Error, OSError) as e:
        integrity.stop_if_damaged(e)
        raise Failed(f"the token is in {path}, but {step} failed; run `ork token` again to complete it") from None


def cmd_token(a):
    if a.words:
        raise Usage("`token` takes no argument, the token comes on stdin; make a new token, because the shell's "
                    "history has this one")
    no_core_dumps()
    token = read_token()
    cfg = settings()
    path, setting_needed = choose(cfg[SETTING])
    trial(cfg, token)
    write(path, token)
    complete(path, setting_needed)
    print(f"the token is kept in {path}")


class Words(argparse.Action):
    """Takes every word after `token`, so that argparse never prints one back; -h or --help alone give the help."""

    def __call__(self, parser, namespace, values, option_string=None):
        if values in (["-h"], ["--help"]):
            parser.print_help()
            parser.exit()
        setattr(namespace, self.dest, values)


def args_token(s):
    x = s.add_parser("token", help="take the agent token on stdin, try it with Claude and store it", add_help=False,
                     prefix_chars="\0",
                     description="Reads the agent token of `claude setup-token` from stdin, or asks for it without "
                     "echo in a terminal, tries it with one short answer of Claude and only then stores it. It takes "
                     "no argument.")
    x.add_argument("words", nargs=argparse.REMAINDER, action=Words, help=argparse.SUPPRESS)
    x.set_defaults(f=cmd_token)
