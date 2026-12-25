"""`ork service on|off`: the runner as a systemd user service, turned on after a passed sandbox check and off again."""
import os
import pwd
import re
import shlex
import stat
import subprocess

from . import service, snapshot, store, systemd
from ..sandbox import check
from ..state import core, schema
from ..state.core import Failed, Refused


WAIT_S = 120
LOGINCTL_S = 30
UP = ("active", "reloading")
PATH_LINE = re.compile(r'(?m)^Environment="?PATH=.*$')
ENVIRONMENT_LINE = re.compile(r"(?m)^[ \t]*Environment[ \t]*=(.*)$")
OWN_LINES = ("Environment=", "ExecStart=")
NEW_MODE = 0o600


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


def expanded(word):
    """word with the specifiers that ork can expand as systemd does, None when it holds another one."""
    known = {"%": "%", "h": os.path.expanduser("~")}
    if any(c not in known for c in re.findall(r"%(.)", word)):
        return None
    return re.sub(r"%(.)", lambda m: known[m[1]], word)


def joined(text):
    """The text of a unit with its lines as systemd reads them: a line that ends in a backslash goes on in the next
    one, also past comment lines. Comment lines are left out."""
    lines, open_line = [], ""
    for line in text.split("\n"):
        if line.lstrip().startswith(("#", ";")):
            continue
        line = open_line + line
        if (len(line) - len(line.rstrip("\\"))) % 2:
            open_line = line[:-1] + " "
        else:
            lines.append(line)
            open_line = ""
    return "\n".join([*lines, open_line])


def unit_variables(text):
    """{name: value} of the ORK_ variables that systemd reads from the Environment= lines of a unit; the value is None
    when ork cannot tell it. The reason that ork itself writes into the notify unit is left out."""
    found = {}
    for line in ENVIRONMENT_LINE.findall(joined(text)):
        try:
            words = shlex.split(line)
        except ValueError:
            found.update(dict.fromkeys(re.findall(r"\bORK_\w+(?==)", line)))
            continue
        for word in words:
            name, equals, value = word.partition("=")
            if equals and name.startswith("ORK_") and word != service.NOTIFY_REASON:
                found[name] = expanded(value)
    return found


def shell_variables():
    """{file name: {name: value}} of the ORK_ variables that units written from this shell get."""
    shell = {name: os.environ[name] for name in service.UNIT_VARIABLES if name in os.environ}
    return dict.fromkeys((service.runner_unit(), service.notify_unit()), shell)


def refuse_lost(*new):
    """Refuse before any change when an ORK_ variable of an installed unit file is not in each of `new`, the variables
    of the units to write, with the same value. No value is shown."""
    lost, values = {}, {}
    for unit in (service.runner_unit(), service.notify_unit()):
        for name, value in unit_variables(read_unit(unit) or "").items():
            values.setdefault(name, set()).add(value)
            if value is None or any(units.get(unit, {}).get(name) != value for units in new):
                lost.setdefault(name, []).append(unit_path(unit))
    if not lost:
        return
    settable = sorted(name for name in lost if name in service.UNIT_VARIABLES and len(values[name]) == 1
                      and None not in values[name] and os.environ.get(name) not in values[name])
    others = sorted(set(lost) - set(settable))
    said = ["ork changes nothing: the new unit files would lose or change "
            + "; ".join(f"{name} of {' and '.join(paths)}" for name, paths in sorted(lost.items())) + "."]
    if settable:
        said.append(f"Set {', '.join(settable)} in this shell to the value that the unit file has, and run the command"
                    " again.")
    if others:
        said.append(f"Setting {', '.join(others)} in the shell does not help: move it out of the unit file into a"
                    " drop-in with `systemctl --user edit <unit>`, delete it in the unit file, and run the command"
                    " again.")
    raise Refused(" ".join(said))


def mode_of(path):
    """The permission bits of the file, None when there is none."""
    try:
        return stat.S_IMODE(os.stat(path).st_mode)
    except FileNotFoundError:
        return None


def write_file(path, data, mode):
    """Write data beside path and rename it over path, so that path never holds a part of it. The file is at no moment
    open to more users than mode says."""
    beside = f"{path}.{os.getpid()}.new"
    try:
        if os.path.lexists(beside):
            os.unlink(beside)
        with open(os.open(beside, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "wb") as f:
            os.fchmod(f.fileno(), mode)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(beside, path)
    finally:
        if os.path.lexists(beside):
            os.unlink(beside)


def replace_file(path, text, mode):
    try:
        write_file(path, text.encode("utf-8", "surrogateescape"), mode)
    except OSError as e:
        raise Failed(f"{path} cannot be written: {e.strerror}.") from None


def rest_of(text):
    return [line for line in text.splitlines() if not line.startswith(OWN_LINES)]


def write(texts):
    """Write the unit files. The PATH line of an installed runner stays; a file that someone else may have changed is
    kept as <name>.old."""
    path_line = PATH_LINE.search(joined(read_unit(service.runner_unit()) or ""))
    try:
        os.makedirs(os.path.dirname(unit_path("")), exist_ok=True)
    except OSError as e:
        raise Failed(f"{unit_path('')} cannot be made: {e.strerror}.") from None
    for name, text in texts.items():
        if path_line:
            text = PATH_LINE.sub(lambda m: path_line[0], text)
        old = read_unit(name)
        mode = NEW_MODE if old is None else mode_of(unit_path(name))
        if old is not None and rest_of(old) != rest_of(text):
            before = mode_of(unit_path(name) + ".old")
            replace_file(unit_path(name) + ".old", old, mode if before is None else mode & before)
            say(f"{unit_path(name)} differed from the new unit; its old text is kept as {unit_path(name)}.old")
        replace_file(unit_path(name), text, mode)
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
    refuse_lost(shell_variables())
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
