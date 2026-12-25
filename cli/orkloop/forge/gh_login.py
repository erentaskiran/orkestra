"""ork gh-login: logs gh in to github.com without a terminal and lets git use the login."""
import json
import os
import re
import select
import subprocess
import time

from ..state import core
from ..state.core import Failed, tail


CODE_LIMIT_S = 60
LOGIN_LIMIT_S = 1200
SETUP_LIMIT_S = 60
ADDRESS = "https://github.com/login/device"
CODE = re.compile(r"(?<![\w-])[A-Z0-9]{4}-[A-Z0-9]{4}(?![\w-])")
COLOUR = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def args_gh_login(s):
    x = s.add_parser("gh-login", help="log gh in to github.com: prints the one-time code as one line of JSON and waits")
    x.set_defaults(f=cmd_gh_login)


def cmd_gh_login(a):
    env = {k: v for k, v in os.environ.items() if k not in ("GH_DEBUG", "DEBUG")}
    _login([core.GH, "auth", "login", "--web", "--hostname", "github.com", "--git-protocol", "https",
            "--scopes", "workflow"], env, limit=CODE_LIMIT_S)
    code, out = core.sh([core.GH, "auth", "setup-git", "--hostname", "github.com"], check=False, env=env,
                        limit=SETUP_LIMIT_S)
    if code != 0:
        raise Failed("gh is logged in, but git does not use the login yet. Run this command: "
                     f"gh auth setup-git --hostname github.com\n{tail(out)}")


def _login(cmd, env, limit):
    """Run gh's login, print the line with its code as soon as it has named the code and the address, and wait for it.
    Failed when it is not done in time, ends with an error or names no line. No gh is left running, however this ends."""
    try:
        p = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    except OSError as e:
        raise Failed(f"cannot run gh: {e}") from None
    said, printed = bytearray(), False
    try:
        end = time.monotonic() + limit
        read = 0
        code = address = None
        while True:
            left = end - time.monotonic()
            if left <= 0 or not select.select([p.stderr], [], [], left)[0]:
                raise subprocess.TimeoutExpired(cmd, limit)
            data = os.read(p.stderr.fileno(), 4096)
            said += data
            stop = said.rfind(b"\n") + 1 if data else len(said)
            for line in COLOUR.sub("", said[read:stop].decode(errors="replace")).splitlines():
                found = CODE.search(line)
                code = code or (found and found.group())
                if any(word.rstrip(".,") == ADDRESS for word in line.split()):
                    address = ADDRESS
            read = stop
            if not printed and code and address:
                print(json.dumps({"code": code, "url": address}, separators=(",", ":")), flush=True)
                printed, limit = True, LOGIN_LIMIT_S
                end = time.monotonic() + limit
            if not data:
                break
        p.wait(timeout=max(0, end - time.monotonic()))
    except subprocess.TimeoutExpired:
        what = "was not finished" if printed else "named no code and address"
        raise Failed(f"gh auth login {what} after {limit:g} s and was ended\n{_last(said)}") from None
    finally:
        p.kill()
        p.wait()
        p.stderr.close()
    if p.returncode != 0:
        raise Failed(f"gh auth login ended with exit {p.returncode}\n{_last(said)}")
    if not printed:
        raise Failed(f"gh auth login ended without a code and address\n{_last(said)}")


def _last(said):
    return tail(said.decode(errors="replace")) or "gh said nothing"
