"""`ork service on|off`: the runner as a systemd user service, turned on after a passed sandbox check and off again."""
import os
import pwd
import re
import shlex
import subprocess

from . import service, snapshot, store, systemd
from ..sandbox import check
from ..state import core, schema
from ..state.core import Failed, Refused


WAIT_S = 120
LOGINCTL_S = 30
UP = ("active", "reloading")
PATH_LINE = re.compile(r'(?m)^Environment="?PATH=.*$')
OWN_LINES = ("Environment=", "ExecStart=")


def args_service(s):
    x = s.add_parser("service", help="turn the runner on as a systemd user service, after a passed sandbox check,"
                     " or off again")
    x.add_argument("switch", choices=("on", "off"))
    x.set_defaults(f=cmd_service)


def cmd_service(a):
    turn_on() if a.switch == "on" else turn_off()


def say(text):
    print(text, flush=True)


def answer(program, limit, call):
    """What call() gives; a program that cannot be run or gives no answer ends the command with one sentence."""
    try:
        return call()
    except subprocess.TimeoutExpired:
        raise Failed(f"{program} gave no answer in {limit} s.") from None
    except OSError as e:
        raise Failed(f"{program} cannot be run: {e.strerror}.") from None


def systemctl(*args, limit=10):
    """The output of `systemctl --user`, which has to succeed."""
    rc, out = answer("systemctl", limit, lambda: systemd.loop_systemctl(*args, limit=limit))
    if rc != 0:
        raise Failed(f"`systemctl --user {' '.join(args)}` failed with exit {rc}.")
    return out


def loginctl(*args):
    command = [os.environ.get("ORK_LOGINCTL", "loginctl"), *args]
    return answer("loginctl", LOGINCTL_S, lambda: subprocess.run(command, capture_output=True, text=True,
                                                                 errors="replace", timeout=LOGINCTL_S))


def unit_path(name):
    return os.path.expanduser(f"~/.config/systemd/user/{name}")


def read_unit(name):
    """The text of the installed unit file, None when there is none."""
    try:
        with open(unit_path(name), encoding="utf-8", errors="surrogateescape") as f:
            return f.read()
    except FileNotFoundError:
        return None
    except OSError as e:
        raise Refused(f"{unit_path(name)} cannot be read: {e.strerror}.") from None


def installed_ork(unit):
    """The ork.py that the ExecStart of the installed unit file starts, else None."""
    found = re.search(r"(?m)^ExecStart=(.*)$", read_unit(unit) or "")
    if not found:
        return None
    line = re.sub(r"%([%h])", lambda m: "%" if m[1] == "%" else os.path.expanduser("~"), found[1])
    try:
        words = shlex.split(line.replace("$$", "$"))
    except ValueError:
        return None
    return next((w for w in words if os.path.basename(w) == "ork.py"), None)


def same_ork(path):
    """Whether path is cli/ork.py or scripts/ork.py of the checkout that runs now, or, for an ork that is a version in
    core.versions_root(), the ork.py of any version there."""
    if core.version_of(os.path.join(core.CHECKOUT, "cli", "ork.py")) and core.version_of(path):
        return True
    folder = os.path.dirname(os.path.realpath(path))
    return (os.path.basename(folder) in ("cli", "scripts")
            and os.path.dirname(folder) == os.path.realpath(core.CHECKOUT))


def state(unit):
    return systemctl("show", "-p", "ActiveState", "--value", unit).strip()


def refuse_foreign(unit):
    """Refuse before any change when the runner unit belongs to another HOME or another ork; else whether systemd has
    it from a file."""
    fragment = systemctl("show", "-p", "FragmentPath", "--value", unit).strip()
    path = unit_path(unit)
    if fragment and os.path.realpath(fragment) != os.path.realpath(path):
        raise Refused(f"systemd has {unit} from {fragment}, not from {path}; ork changes nothing.")
    if os.path.lexists(path):
        ork = installed_ork(unit)
        if ork is None:
            raise Refused(f"{path} has no ExecStart that names an ork.py; ork changes nothing.")
        if not same_ork(ork):
            raise Refused(f"{path} starts another ork, {ork}; ork changes nothing.")
    return bool(fragment)


def replace_file(path, text):
    """Write text beside path and rename it over path, so that path never holds a part of it."""
    beside = f"{path}.{os.getpid()}.new"
    try:
        with open(beside, "w", encoding="utf-8", errors="surrogateescape") as f:
            f.write(text)
        os.replace(beside, path)
    except OSError as e:
        if os.path.lexists(beside):
            os.unlink(beside)
        raise Failed(f"{path} cannot be written: {e.strerror}.") from None


def rest_of(text):
    return [line for line in text.splitlines() if not line.startswith(OWN_LINES)]


def write(texts):
    """Write the unit files. The PATH line of an installed runner stays; a file that someone else may have changed is
    kept as <name>.old."""
    path_line = PATH_LINE.search(read_unit(service.runner_unit()) or "")
    try:
        os.makedirs(os.path.dirname(unit_path("")), exist_ok=True)
    except OSError as e:
        raise Failed(f"{unit_path('')} cannot be made: {e.strerror}.") from None
    for name, text in texts.items():
        if path_line:
            text = PATH_LINE.sub(lambda m: path_line[0], text)
        old = read_unit(name)
        if old is not None and rest_of(old) != rest_of(text):
            replace_file(unit_path(name) + ".old", old)
            say(f"{unit_path(name)} differed from the new unit; its old text is kept as {unit_path(name)}.old")
        replace_file(unit_path(name), text)
        say(f"wrote {unit_path(name)}")


def restart(unit):
    """Start the unit anew and wait for its READY; False when it did not start or systemctl gave no answer."""
    try:
        return systemd.loop_systemctl("restart", unit, limit=WAIT_S)[0] == 0
    except (OSError, subprocess.SubprocessError):
        return False


def runner_in_terminal():
    c = schema.db()
    try:
        return snapshot.runner_since(c, store.loop_profile(c), store.loop_clock()) is not None
    finally:
        c.close()


def keep_lingering():
    user = pwd.getpwuid(os.getuid()).pw_name

    def lingers():
        p = loginctl("show-user", user, "-p", "Linger", "--value")
        return p.returncode == 0 and p.stdout.strip() == "yes"

    if not lingers():
        p = loginctl("--no-ask-password", "enable-linger", user)
        if p.returncode != 0 or not lingers():
            raise Failed("lingering is off and the system does not let ork turn it on; run "
                         f"`sudo loginctl enable-linger {user}`, then `ork service on` again.")
        say(f"turned lingering on for {user}")
    else:
        say(f"lingering is on for {user}")


def check_passed():
    c = schema.db()
    try:
        cli = check.cli_identity(check.profile_cfg(c))
    finally:
        c.close()
    try:
        st = check.load()
    except OSError:
        st = None
    return isinstance(st, dict) and bool(st.get("ok")) and st.get("cli") == cli


def turn_on():
    unit = service.runner_unit()
    refuse_foreign(unit)
    now = state(unit)
    if now in UP:
        say(f"the runner is on already: {unit} is {now}; nothing is changed")
        return
    old = service.old_unit()
    if old and not os.path.lexists(unit_path(unit)):
        raise Refused(f"the runner is installed under its old name {old}; run the command after `# then:` in the last"
                      " line of `ork loop runner --units`, with the units written as docs/setup.md says.")
    if now != "activating" and runner_in_terminal():
        raise Refused("a runner is on in a terminal; stop it first, because two runners must not work on one state"
                      " folder.")
    keep_lingering()
    if check_passed():
        say("the sandbox check has passed for this agent CLI")
    else:
        say("running the sandbox check")
        ok, failed = check.check()
        if not ok:
            raise Failed(f"the sandbox check failed: {', '.join(failed)}; no unit is written and the runner stays off.")
        say("the sandbox check passed")
    write(service.unit_texts())
    systemctl("daemon-reload")
    say("systemd reloaded its units")
    systemctl("enable", unit)
    say(f"enabled {unit}")
    say(f"starting {unit}")
    if not restart(unit):
        journal = f"journalctl --user -u {unit}"
        try:
            systemctl("disable", "--now", unit, limit=WAIT_S)
        except Failed as e:
            raise Failed(f"{unit} did not start and could not be disabled ({str(e).rstrip('.')}); see `{journal}`.") from None
        raise Failed(f"{unit} did not start, so it is disabled again; see `{journal}`.")
    say(f"the runner is on: {unit}")


def turn_off():
    unit = service.runner_unit()
    known = refuse_foreign(unit)
    if not known and not os.path.lexists(unit_path(unit)):
        old = service.old_unit()
        say(f"no runner service is installed ({unit}); nothing is changed"
            + (f". {old}, its old name, is installed: see the last line of `ork loop runner --units`" if old else ""))
        return
    systemctl("disable", "--now", unit, limit=WAIT_S)
    say(f"the runner is off: {unit}")
    say("rounds and steps that run go on to their end and are picked up when the runner is on again")
