"""ork setup: what this machine still lacks before the first loop, as one line of JSON.

It writes nothing. ork.db, when there is one, is read over snapshot.connect() inside one read transaction, and the
programs are started after it is closed. A program that is missing or gives no answer makes only its own part false.
FORMAT goes up when a key goes away or changes its meaning, not when a key is added."""
import json
import os
import re
import shlex
import shutil
import sqlite3
import subprocess

from . import service, snapshot, store
from ..forge import pull
from ..round import collect, launch
from ..sandbox import check, probe
from ..state import core
from ..state.config import LOOP_KEYS, LOOP_ROLES


FORMAT = 1
LIMIT_S = 10
GIT_LEAST = (2, 31)
OS_RELEASE = "/etc/os-release"
APT = "sudo apt install git bubblewrap socat gh curl"
DNF = "sudo dnf install git bubblewrap socat gh curl"
PACMAN = "sudo pacman -S --needed git bubblewrap socat github-cli curl"
FAMILIES = {"debian": APT, "ubuntu": APT, "fedora": DNF, "rhel": DNF, "arch": PACMAN}
CLAUDE_FIX = "curl -fsSL https://claude.ai/install.sh | bash"
IDENTITY_FIX = 'git config --global user.name "Your Name"\ngit config --global user.email "you@example.com"'
USERNS_FIX = ("sudo apt install apparmor-profiles\n"
              "sudo install -m644 /usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/\n"
              "sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict")


def args_setup(s):
    x = s.add_parser("setup", help="what this machine still lacks before the first loop, as one line of JSON; writes"
                     " nothing")
    x.set_defaults(f=cmd_setup)


def cmd_setup(a):
    path = os.path.abspath(os.path.join(core.STATE, "ork.db"))
    try:
        line = json.dumps(answer(path), separators=(",", ":"), allow_nan=False)
    except (core.Usage, core.Failed):
        raise
    except (sqlite3.Error, UnicodeDecodeError) as e:
        raise core.Failed(snapshot.unreadable(path, e)) from None
    except Exception as e:
        raise core.Failed(f"ork setup could not read this machine: {type(e).__name__}: {snapshot.one_line(e)}") from None
    print(line)


def answer(path):
    prof, queued, repos, refused_at, runner_on = read(path)
    cfg = {key: store.loop_live(prof, key) for key in LOOP_KEYS}
    package = package_line()
    out = {"format": FORMAT, "version": snapshot.version(), "path": os.path.realpath(core.ORK_SCRIPT),
           "needs": needs(cfg, package), "token": token_part(cfg, refused_at), "github": github(package),
           "runner": runner(cfg, runner_on),
           "budget": {name: snapshot.limit_value(cfg[f"budget.{name}"])
                      for name in ("round_usd", "loop_usd", "daily_usd")},
           "queued": queued, "repos": repos}
    return snapshot.hide(out, snapshot.secrets(prof))


def read(path):
    """(profile, queued, repos, when the last ended round was refused its token or None, runner on) from ork.db; the
    defaults when there is none."""
    if not os.path.lexists(path):
        return {}, 0, [], None, False
    snapshot.refuse_emptied(path)
    c = snapshot.connect()
    try:
        c.execute("BEGIN")
        prof = {k: str(v) for k, v in store.loop_profile(c).items() if v is not None}
        queued = c.execute("SELECT COUNT(*) FROM loops WHERE state NOT IN ('done', 'cancelled', 'parked', 'paused')"
                           ).fetchone()[0]
        repos = [repo_row(c, job) for job in c.execute(
            "SELECT id, state, repo, landing, suite, setup FROM jobs WHERE state IN ('draft', 'next', 'open')"
            " AND repo<>'' ORDER BY created, rowid").fetchall()]
        last = c.execute("SELECT ended, error FROM loop_units WHERE kind='round' AND ended IS NOT NULL"
                         " ORDER BY ended DESC, id DESC LIMIT 1").fetchone()
        on = snapshot.runner_since(c, prof, store.loop_clock()) is not None
    finally:
        c.close()
    refused = last is not None and str(last["error"]).startswith(collect.TOKEN_REFUSED)
    return prof, queued, repos, store.epoch(last["ended"]) if refused else None, on


def repo_row(c, job):
    return {"job": job["id"], "repo": job["repo"], "landing": job["landing"] or None, "suite": job["suite"] or None,
            "setup": job["setup"] or None,
            "ready": job["state"] != "draft" and core.check_passed(c, job["id"], None, "preflight")}


def answered(argv, cwd=None):
    """(finished process, None) of argv, or (None, why) when the program is missing or gives no answer."""
    try:
        return subprocess.run(argv, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                              errors="replace", timeout=LIMIT_S), None
    except subprocess.TimeoutExpired:
        return None, f"{argv[0]} gave no answer in {LIMIT_S} s"
    except (OSError, ValueError) as e:
        return None, f"{argv[0]} does not start: {snapshot.one_line(e)}"


def row(name, ok, text, fix):
    return {"id": name, "ok": ok, "text": text, "fix": None if ok else fix}


def package_line():
    """The command that installs the packages on this family of systems; None for an unknown one."""
    found = {}
    try:
        with open(OS_RELEASE, encoding="utf-8", errors="replace") as f:
            for line in f:
                key, sep, value = line.strip().partition("=")
                if sep:
                    found[key] = value.strip("\"'")
    except OSError:
        return None
    names = [found.get("ID", ""), *found.get("ID_LIKE", "").split()]
    return next((FAMILIES[name] for name in names if name in FAMILIES), None)


def needs(cfg, package):
    path = ":".join(os.path.expanduser(p) for p in cfg["loop.step_path"].split(":"))
    git, git_answers = git_row(package)
    bwrap_name = os.environ.get("ORK_BWRAP", "bwrap")
    bwrap = shutil.which(bwrap_name)
    return [git,
            row("bwrap", bool(bwrap), bwrap or f"{bwrap_name} is not on PATH", package),
            userns_row(bwrap),
            path_row("socat", os.environ.get("ORK_SOCAT", "socat"), path, package),
            timeout_row(cfg["loop.timeout_bin"]),
            systemd_row(),
            path_row("claude", "claude", path, CLAUDE_FIX),
            identity_row(git_answers)]


def git_row(package):
    """(the row of git, whether git answered at all)."""
    done, why = answered(["git", "--version"])
    if done is None:
        return row("git", False, why, package), False
    found = re.search(r"git version (\d+)\.(\d+)(\.\d+)?", done.stdout)
    if done.returncode or not found:
        return row("git", False, f"git --version gave no version (exit {done.returncode})", package), True
    version = found.group(0).removeprefix("git version ")
    ok = (int(found.group(1)), int(found.group(2))) >= GIT_LEAST
    least = ".".join(map(str, GIT_LEAST))
    return row("git", ok, f"git {version}" + ("" if ok else f", ork needs {least} or newer"), package), True


def userns_row(bwrap):
    if not bwrap:
        return row("userns", False, "not known yet: bwrap is needed first", None)
    done, why = answered([bwrap, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--unshare-pid", "--",
                          "true"])
    if done is not None and not done.returncode:
        return row("userns", True, "bwrap starts a sandbox", None)
    text = why or f"bwrap does not start a sandbox (exit {done.returncode}): {probe.err_tail(done.stderr)}"
    return row("userns", False, text, USERNS_FIX if probe.apparmor_restricts_userns() else None)


def path_row(name, program, path, fix):
    found = shutil.which(program, path=path)
    return row(name, bool(found), found or f"{program} is not on loop.step_path {path}", fix)


def timeout_row(program):
    ok = os.path.isfile(program) and os.access(program, os.X_OK)
    return row("timeout", ok, program if ok else f"loop.timeout_bin {program} is not a program", None)


def systemd_row():
    done, why = answered([os.environ.get("ORK_SYSTEMCTL", "systemctl"), "--user", "show", "--property=Version"])
    if done is not None and not done.returncode:
        return row("systemd", True, "systemctl --user answers", None)
    text = why or f"systemctl --user fails (exit {done.returncode}): {probe.err_tail(done.stderr)}"
    return row("systemd", False, text, None)


def identity_row(git_answers):
    if not git_answers:
        return row("identity", False, "not known yet: git is needed first", IDENTITY_FIX)
    done, why = answered(["git", "config", "--get-regexp", r"^user\.(name|email)$"], cwd="/")
    if done is None:
        return row("identity", False, why, IDENTITY_FIX)
    if done.returncode not in (0, 1):
        return row("identity", False, f"git config fails (exit {done.returncode}): {probe.err_tail(done.stderr)}",
                   IDENTITY_FIX)
    found = dict(line.partition(" ")[::2] for line in done.stdout.splitlines())
    missing = [key for key in ("user.name", "user.email") if not found.get(key, "").strip()]
    if missing:
        return row("identity", False, f"git has no {' and no '.join(missing)}", IDENTITY_FIX)
    return row("identity", True, f"{found['user.name']} <{found['user.email']}>", None)


def token_part(cfg, refused_at):
    since = text = None
    try:
        if launch.loop_auth_token(cfg):
            since = int(os.path.getmtime(launch.loop_auth_token_path(cfg)))
        else:
            text = f"{launch.loop_auth_token_path(cfg)} is empty"
    except (core.Refused, OSError, ValueError) as e:
        if cfg["loop.auth_token_file"] not in ("", "unset"):
            text = snapshot.one_line(e)
    refused = since is not None and refused_at is not None and refused_at > since
    return {"set": since is not None, "since": since, "refused": refused, "text": text}


def github(package):
    """gh, asked as ork preflight and ork plan-new ask it."""
    try:
        code, out = pull.gh("auth", "status", check=False)
    except OSError:
        return {"gh": False, "login": False, "text": None, "fix": package}
    return {"gh": True, "login": code == 0, "text": out.strip() if code else None, "fix": None}


def runner(cfg, on):
    try:
        st = check.load()
    except OSError:
        st = None
    st = st if isinstance(st, dict) else {}
    try:
        passed = st.get("ok") is True and st.get("cli") == check.cli_identity(cfg)
    except (OSError, ValueError, IndexError):
        passed = False
    failed = st.get("failed")
    return {"on": on, "check": passed, "failed": [str(x) for x in failed] if isinstance(failed, list) else [],
            "other": other_ork(), "check_rounds": len(LOOP_ROLES), "check_round_usd": float(probe.PROBE_USD)}


def other_ork():
    """The ork.py that the installed runner unit starts when it is not of this checkout, else None."""
    try:
        with open(os.path.expanduser(f"~/.config/systemd/user/{service.runner_unit()}"), encoding="utf-8",
                  errors="replace") as f:
            start = re.search(r"(?m)^ExecStart=(.+)$", f.read())
        words = shlex.split(start.group(1).replace("%%", "%").replace("$$", "$")) if start else []
    except (OSError, ValueError):
        return None
    script = next((w for w in words if os.path.basename(w) == "ork.py"), None)
    if script is None:
        return None
    ours = os.path.realpath(core.CHECKOUT)
    own = {os.path.join(ours, folder, "ork.py") for folder in ("cli", "scripts")}
    found = {os.path.realpath(script), os.path.join(os.path.realpath(os.path.dirname(script)), "ork.py")}
    return None if own & found else script
