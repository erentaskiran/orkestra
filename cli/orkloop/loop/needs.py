"""ork setup: what this machine still lacks before the first loop, as one line of JSON.

It writes nothing. ork.db, when there is one, is read over snapshot.connect() inside one read transaction, and the
programs are started after it is closed. A program that is missing or gives no answer makes only its own part false.
FORMAT goes up when a key goes away or changes its meaning, not when a key is added."""
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess

from . import admission, livereader, service, service_switch, snapshot, start, store
from ..forge import pull
from ..round import collect, launch
from ..sandbox import check, isolation, probe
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
USERNS_FIX = """{
sudo tee /etc/apparmor.d/bwrap >/dev/null <<'EOF'
abi <abi/4.0>,
include <tunables/global>

profile bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,
  include if exists <local/bwrap>
}
EOF
if [ -e /etc/apparmor.d/bwrap-userns-restrict ]; then
  sudo mkdir -p /etc/apparmor.d/disable
  sudo ln -sfn /etc/apparmor.d/bwrap-userns-restrict /etc/apparmor.d/disable/bwrap-userns-restrict
  sudo apparmor_parser -R /etc/apparmor.d/bwrap-userns-restrict
fi
sudo apparmor_parser -r /etc/apparmor.d/bwrap
}"""
USERNS_TOLD = ("AppArmor restricts user namespaces here. The fix lets bwrap, and with it every program that starts it,"
               " make user namespaces, which Ubuntu restricts")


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
           "queued": queued, "repos": repos, "live": livereader.state(prof, LIMIT_S)}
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
    claude = path_row("claude", "claude", path, CLAUDE_FIX)
    return [git,
            row("bwrap", bool(bwrap), bwrap or f"{bwrap_name} is not on PATH", package),
            userns_row(bwrap),
            path_row("socat", os.environ.get("ORK_SOCAT", "socat"), path, package),
            timeout_row(cfg["loop.timeout_bin"]),
            systemd_row(),
            claude,
            identity_row(git_answers),
            curl_row(claude["ok"], package),
            room_row(cfg, "memory", "admission.min_mem_gb", start.mem_available_gb),
            room_row(cfg, "disk", "admission.min_disk_gb", state_disk_gb)]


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
    done, why = answered(isolation.nested_bwrap_argv(bwrap))
    if done is not None and not done.returncode:
        return row("userns", True, "a bwrap inside a bwrap starts", None)
    text = why or f"a bwrap inside a bwrap does not start (exit {done.returncode}): {probe.err_tail(done.stderr)}"
    if not probe.apparmor_restricts_userns():
        return row("userns", False, text, None)
    return row("userns", False, f"{text}. {USERNS_TOLD}", USERNS_FIX)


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


def curl_row(claude_there, package):
    found = shutil.which("curl")
    if found:
        return row("curl", True, found, None)
    if claude_there:
        return row("curl", True, "curl is not on PATH; only the installation of claude needs it", None)
    return row("curl", False, "curl is not on PATH, and the installation of claude needs it", package)


def state_disk_gb():
    """Free GiB where admission measures it: the state folder, or the nearest folder above it while it is not made."""
    folder = core.STATE if os.path.isabs(core.STATE) else os.path.join(os.getcwd(), core.STATE)
    while True:
        try:
            os.stat(folder)
            return start.disk_free_gb(folder)
        except FileNotFoundError:
            parent = os.path.dirname(folder)
            if parent == folder:
                raise
            folder = parent


def room_row(cfg, name, key, measure):
    """A row of what is free now against the limit of admission; it has no fix, as nothing to paste makes room."""
    try:
        free = measure()
    except (OSError, ValueError, KeyError) as e:
        why = f"no {e} in meminfo" if isinstance(e, KeyError) else snapshot.one_line(e)
        return row(name, False, f"free {name} could not be measured: {why}", None)
    limit = admission.effective(cfg, key)
    ok = free >= limit
    text = f"{math.floor(free * 100) / 100:.2f} GB of {name} free"
    if not ok:
        text += (f", ork starts no loop below {str(limit).removesuffix('.0')} GB;"
                 f" `ork config-set {key} <GB>` changes this limit")
    return row(name, ok, text, None)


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
    """The ork.py that the installed runner unit starts when it is another ork, else None."""
    try:
        script = service_switch.installed_ork(service.runner_unit())
    except core.Refused:
        return None
    return None if script is None or service_switch.same_ork(script) else script
