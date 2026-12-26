"""ork install: the ork of a package is copied into the user's folder, one folder per version, and the runner changes
to it. R is core.versions_root(); R/current and R/previous are links to a version folder. A folder with the name of a
version is complete: it gets that name by a rename, and loses it by one before it is removed. Only its reader of agent
sessions, cli/bin, is compared with the package each time and repaired."""
import contextlib
import fcntl
import filecmp
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

from . import service, service_switch
from ..state import core
from ..state.core import Failed, Refused, Usage


FILES = ("VERSION", "LICENSE", "README.md", "install.sh", "scripts/ork.py")
FOLDERS = ("cli", "skills", "docs")
READER = os.path.join("cli", "bin", "ork-read")
VERSION = re.compile(r"[0-9]+(\.[0-9]+)*")
ON = (*service_switch.UP, "activating")
UNITS_S = 60
HEADER = re.compile(r"(?m)^# ~/\.config/systemd/user/(\S+)\n")


def args_install(s):
    x = s.add_parser("install", help="copy the ork of a package into your folder, one folder per version, and restart"
                     " the runner with it")
    x.add_argument("--back", action="store_true", help="change to the version before; copies nothing")
    x.add_argument("--anyway", action="store_true", help="install beside another ork; its runner unit is not touched")
    x.set_defaults(f=cmd_install)


def cmd_install(a):
    try:
        checked(a.back, a.anyway)
        os.makedirs(core.versions_root(), exist_ok=True)
        with locked():
            target, current, ours = checked(a.back, a.anyway)
            if ours:
                refuse_lost_variables(a.back, target, current)
            remove_leftovers()
            if not a.back:
                copy_package(target)
            write_wrapper()
            change(target, current, ours)
            remove_old(target)
    except OSError as e:
        raise Failed(f"ork install stopped: {reason(e)}.") from None


def reason(e):
    if isinstance(e, shutil.Error):
        return str(e.args[0][0][2])
    return f"{e.strerror}: {e.filename}" if e.strerror and e.filename else e.strerror or str(e)


def inside(name):
    return os.path.join(core.versions_root(), name)


@contextlib.contextmanager
def locked():
    """One lock for the whole command, on the folder R itself."""
    fd = os.open(core.versions_root(), os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def linked(name):
    """The version that the link R/<name> leads to, None without such a link or when it leads to no version."""
    path = inside(name)
    if not os.path.islink(path) or not os.path.isdir(path):
        return None
    version = core.version_of(os.path.join(path, "cli", "ork.py"))
    return version if version and VERSION.fullmatch(version) else None


def number(version):
    return tuple(int(part) for part in version.split("."))


def package_version():
    path = os.path.join(core.CHECKOUT, "VERSION")
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read().strip()
    except (OSError, UnicodeDecodeError):
        raise Failed(f"{path} cannot be read; ork changes nothing.") from None
    if not VERSION.fullmatch(text):
        raise Failed(f"{path} holds no version; ork changes nothing.")
    return text


def checked(back, anyway):
    """(the version to change to, the present one or None, whether the installed runner unit is one to write), after
    every refusal. It changes nothing."""
    if os.path.lexists(os.path.join(core.CHECKOUT, ".git")):
        raise Refused(f"{core.CHECKOUT} is a git checkout; `ork install` is for the ork of a package.")
    current = linked("current")
    if back:
        target = linked("previous")
        if target is None:
            raise Usage("there is no version before this one.")
    else:
        target = package_version()
        if current and number(target) < number(current):
            raise Refused(f"{target} is older than the installed {current}; `ork install --back` goes to the version"
                          " before.")
    ours = unit_is_ours(anyway)
    db = os.path.abspath(os.path.join(core.STATE, "ork.db"))
    if not anyway and os.path.lexists(db) and not os.path.lexists(inside("current")):
        raise Refused(f"another ork made {db}; two orks must not work on one database. {wrapper_advice()}")
    return target, current, ours


def wrapper_advice():
    return ("To go on with that ork, let a wrapper in ~/.local/bin/ork start it; --anyway installs this one beside"
            " it.")


def unit_is_ours(anyway):
    """Whether the installed runner unit starts a version in R. A unit of another ork is refused, or left alone with
    anyway."""
    unit = service.runner_unit()
    path = service_switch.unit_path(unit)
    if not os.path.lexists(path):
        return False
    try:
        ork = service_switch.installed_ork(unit)
    except Refused:
        ork = None
    if ork is None or not core.version_of(ork):
        if anyway:
            return False
        raise Refused(f"{path} starts another ork, {ork or 'which ork cannot read'}. {wrapper_advice()}")
    fragment = service_switch.systemctl("show", "-p", "FragmentPath", "--value", unit).strip()
    if fragment and os.path.realpath(fragment) != os.path.realpath(path):
        raise Refused(f"systemd has {unit} from {fragment}, not from {path}; ork changes nothing.")
    return True


def remove_leftovers():
    for name in os.listdir(core.versions_root()):
        if name.startswith(".new-"):
            path = inside(name)
            if os.path.isdir(path) and not os.path.islink(path):
                shutil.rmtree(path)
            else:
                os.unlink(path)


def flush(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def durable_copy(source, target):
    shutil.copy2(source, target)
    flush(target)


def copy_package(version):
    """Make R/<version> from the ork that runs. When it is there, only its reader is repaired."""
    final = inside(version)
    if os.path.isdir(final):
        repair_reader(version)
        return
    cli = os.path.join(core.CHECKOUT, "cli")

    def left_out(folder, names):
        return {"__pycache__", "tests"} if folder == cli else {"__pycache__"}

    stage = None
    try:
        stage = tempfile.mkdtemp(prefix=".new-", dir=core.versions_root())
        for name in FILES:
            os.makedirs(os.path.dirname(os.path.join(stage, name)), exist_ok=True)
            durable_copy(os.path.join(core.CHECKOUT, name), os.path.join(stage, name))
        for name in FOLDERS:
            shutil.copytree(os.path.join(core.CHECKOUT, name), os.path.join(stage, name), symlinks=True,
                            ignore=left_out, copy_function=durable_copy)
        os.chmod(stage, 0o755)
        for folder, _, _ in os.walk(stage, topdown=False):
            flush(folder)
        os.rename(stage, final)
        flush(core.versions_root())
    except OSError as e:
        raise Failed(f"ork {version} could not be copied to {final}: {reason(e)}.") from None
    finally:
        if stage and os.path.lexists(stage):
            shutil.rmtree(stage, ignore_errors=True)


def same_file(a, b):
    """Whether b is a plain file with the content and the rights of a."""
    return (os.path.isfile(b) and not os.path.islink(b) and os.stat(a).st_mode & 0o777 == os.stat(b).st_mode & 0o777
            and filecmp.cmp(a, b, shallow=False))


def repair_reader(version):
    """Bring cli/bin of R/<version> to that of this package, when the package has a reader. Each file is written beside
    it and renamed, and the reader comes last: after a killed call it still differs, so the next one goes on."""
    source, target = (os.path.dirname(os.path.join(top, READER)) for top in (core.CHECKOUT, inside(version)))
    if not os.path.isfile(os.path.join(core.CHECKOUT, READER)):
        return
    names = sorted(os.listdir(source), key=lambda name: (name == os.path.basename(READER), name))
    beside = inside(f".new-{os.urandom(8).hex()}")
    try:
        wrong = [name for name in names if not same_file(os.path.join(source, name), os.path.join(target, name))]
        if not wrong:
            return
        os.makedirs(target, exist_ok=True)
        for name in wrong:
            durable_copy(os.path.join(source, name), beside)
            os.replace(beside, os.path.join(target, name))
        flush(target)
        flush(os.path.dirname(target))
    except OSError as e:
        raise Failed(f"the reader of ork {version} could not be repaired in {target}: {reason(e)}.") from None
    finally:
        if os.path.lexists(beside):
            os.unlink(beside)
    service_switch.say(f"the reader of agent sessions in ork {version} is repaired")


def write_wrapper():
    """~/.local/bin/ork, only when nothing has that name. os.link never replaces a name."""
    path = os.path.expanduser("~/.local/bin/ork")
    if os.path.lexists(path):
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, beside = tempfile.mkstemp(prefix=".ork-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape") as f:
            f.write("#!/bin/sh\n"
                    f'exec python3 "$(readlink -f {shlex.quote(inside("current"))})/cli/ork.py" "$@"\n')
            f.flush()
            os.fchmod(f.fileno(), 0o755)
            os.fsync(f.fileno())
        with contextlib.suppress(FileExistsError):
            os.link(beside, path)
    finally:
        os.unlink(beside)


def link_value(name):
    path = inside(name)
    return os.readlink(path) if os.path.islink(path) else None


def set_link(name, value):
    beside = inside(f".new-{os.urandom(8).hex()}")
    try:
        os.symlink(value, beside)
        os.replace(beside, inside(name))
        flush(core.versions_root())
    finally:
        if os.path.lexists(beside):
            os.unlink(beside)


def move_links(target, current):
    """`previous` first: a call that is killed between the two is completed by the next one."""
    if current and current != target:
        set_link("previous", current)
    set_link("current", target)


def restore_links(links):
    for name, value in links.items():
        if link_value(name) == value:
            continue
        if value is None:
            os.unlink(inside(name))
        else:
            set_link(name, value)


def printed_units(version):
    """{file name: text} of the units as the version itself prints them."""
    script = os.path.realpath(os.path.join(inside(version), "cli", "ork.py"))
    try:
        done = subprocess.run([sys.executable, "-B", script, "loop", "runner", "--units"], stdin=subprocess.DEVNULL,
                              capture_output=True, encoding="utf-8", errors="surrogateescape", timeout=UNITS_S)
    except subprocess.TimeoutExpired:
        raise Failed(f"ork {version} did not print its units in {UNITS_S} s.") from None
    end = done.stdout.rfind("\n# then: ")
    parts = HEADER.split(done.stdout[:end + 1])
    texts = {name: text[:-1] for name, text in zip(parts[1::2], parts[2::2])}
    if done.returncode or end < 0 or service.runner_unit() not in texts:
        last = done.stderr.strip().splitlines()[-1:]
        raise Failed(f"ork {version} does not print its units (exit {done.returncode}){': ' if last else ''}"
                     f"{''.join(last)}")
    return texts


def file_bytes(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except FileNotFoundError:
        return None


def starts_another(current):
    """Whether the installed runner unit starts another version than `current`, as after a killed call."""
    return current is not None and core.version_of(service_switch.installed_ork(service.runner_unit())) != current


def refuse_lost_variables(back, target, current):
    """The units of a version that is not copied yet get what this ork would write; an installed one prints its own."""
    def variables(version):
        return {name: service_switch.unit_variables(text) for name, text in printed_units(version).items()}

    new = [variables(target) if back else service_switch.shell_variables()]
    if starts_another(current):
        new.append(variables(current))
    service_switch.refuse_lost(*new)


def old_units(names, current):
    """{file name: (bytes or None, mode)} to go back to: the files on disk when they start the version `current`, else
    the units that this version prints, with the installed PATH line. The mode is that of each file on disk."""
    def mode(name):
        found = service_switch.mode_of(service_switch.unit_path(name))
        return service_switch.NEW_MODE if found is None else found

    unit = service.runner_unit()
    if not starts_another(current):
        return {name: (file_bytes(service_switch.unit_path(name)), mode(name)) for name in names}
    path_line = service_switch.PATH_LINE.search(service_switch.joined(service_switch.read_unit(unit) or ""))
    texts = printed_units(current)
    if path_line:
        texts = {name: service_switch.PATH_LINE.sub(lambda m: path_line[0], text) for name, text in texts.items()}
    return {name: (text.encode("utf-8", "surrogateescape"), mode(name)) for name, text in texts.items()}


def put_back(path, data, mode):
    if file_bytes(path) == data and (data is None or service_switch.mode_of(path) == mode):
        return
    if data is None:
        os.unlink(path)
        return
    service_switch.write_file(path, data, mode)


def change(target, current, ours):
    """Change to the version target. With a unit of ours the runner, when it is on, is restarted in one call, and
    `current` moves only after that."""
    links = {name: link_value(name) for name in ("current", "previous")}
    if not ours:
        try:
            move_links(target, current)
        except OSError:
            restore_links(links)
            raise
        service_switch.say(f"ork {target} is installed in {inside(target)}")
        return
    unit = service.runner_unit()
    was_on = service_switch.state(unit) in ON
    texts = printed_units(target)
    old = old_units(texts, current)
    try:
        service_switch.write(texts)
        service_switch.systemctl("daemon-reload")
        if was_on and not service_switch.restart(unit):
            raise Failed(f"{unit} did not start with ork {target}")
        move_links(target, current)
    except (Failed, Refused, OSError) as e:
        why = reason(e) if isinstance(e, OSError) else str(e)
        raise Failed(f"{why.rstrip('.')}. {go_back(unit, old, links, was_on)}"
                     f" The reason stands in `journalctl --user -u {unit}`.") from None
    service_switch.say(f"ork {target} is installed; " + ("the runner runs it" if was_on else "the runner stays off"))


def go_back(unit, old, links, was_on):
    """Put the old unit files and links back and restart the old runner; what the user is told about it."""
    failed = []
    for name, (data, mode) in old.items():
        try:
            put_back(service_switch.unit_path(name), data, mode)
        except OSError as e:
            failed.append(reason(e))
    try:
        restore_links(links)
    except OSError as e:
        failed.append(reason(e))
    try:
        service_switch.systemctl("daemon-reload")
        reloaded = True
    except Failed:
        reloaded = False
    if failed:
        return f"Not everything of the version before could be put back ({failed[0]})."
    started = was_on and service_switch.restart(unit)
    if not was_on:
        state = "the runner was off and stays off"
    elif not started:
        state = "the old version does not run either"
    elif reloaded:
        state = "the old version runs again"
    else:
        state = "the runner was restarted"
    if not reloaded:
        state += ", but systemd could not reload its units"
    return f"The unit files of the version before are back; {state}."


def named_in_processes(names):
    """The names among these versions that the command line of a process names, by the path below R or by its real
    path; all of them when the processes cannot be listed."""
    proc = os.environ.get("ORK_PROC_ROOT", "/proc")
    try:
        pids = [p for p in os.listdir(proc) if p.isdigit()]
    except OSError:
        return set(names)
    roots = {core.versions_root(), os.path.realpath(core.versions_root())}
    patterns = {name: re.compile("(?:" + "|".join(re.escape(os.path.join(root, name)) for root in roots)
                                 + r")(?![0-9A-Za-z_.-])") for name in names}
    found = set()
    for pid in pids:
        try:
            with open(os.path.join(proc, pid, "cmdline"), "rb") as f:
                line = os.fsdecode(f.read())
        except OSError:
            continue
        found.update(name for name, pattern in patterns.items() if pattern.search(line))
    return found


def remove_old(target):
    """Remove every version but the present one, the previous one and those that a process names."""
    keep = {target, linked("current"), linked("previous")}
    old = [name for name in os.listdir(core.versions_root())
           if name not in keep and VERSION.fullmatch(name) and os.path.isdir(inside(name))
           and not os.path.islink(inside(name))]
    for name in set(old) - named_in_processes(old):
        gone = inside(f".new-{os.urandom(8).hex()}")
        try:
            os.rename(inside(name), gone)
        except OSError:
            continue
        shutil.rmtree(gone, ignore_errors=True)
