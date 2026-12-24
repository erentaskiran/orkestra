"""Where a round's files are: unit names, hidden tests, cache, temp, masked paths."""
import hashlib
import os
import re
import secrets
import shutil

from ..loop import store
from ..state import core
from ..state.core import Refused, Usage


DEFAULT_STATE = "~/.local/state/orkestra"


def state_is_default():
    return os.path.abspath(core.STATE) == os.path.abspath(os.path.expanduser(DEFAULT_STATE))


def unit_tag():
    env = os.environ.get("ORK_UNIT_TAG")
    if env is not None:
        if env and not re.fullmatch(r"[a-z0-9]{1,12}", env):
            raise Usage("ORK_UNIT_TAG must match [a-z0-9]{1,12} (or be empty for no tag)")
        return env
    if state_is_default():
        return ""
    return hashlib.sha256(os.path.realpath(core.STATE).encode()).hexdigest()[:6]


def unit_name(rest):
    tag = unit_tag()
    return f"ork-{tag}-{rest}" if tag else f"ork-{rest}"


def path_within(path, root):
    """True when the realpath of path equals the realpath of root or lies inside it."""
    real, base = os.path.realpath(path), os.path.realpath(root)
    return real == base or real.startswith(base.rstrip(os.sep) + os.sep)


def raw_hidden_root():
    env = os.environ.get("ORK_HIDDEN")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    if not state_is_default():
        return os.path.abspath(core.STATE) + "-hidden"
    return os.path.expanduser("~/.local/share/orkestra-hidden")


def raw_cache_root():
    env = os.environ.get("ORK_AGENT_CACHE")
    if env:
        return os.path.abspath(os.path.expanduser(env))
    if not state_is_default():
        return os.path.abspath(core.STATE) + "-cache/agent"
    return os.path.expanduser("~/.cache/orkestra/agent")


def loop_hidden_root():
    """The directory holding every loop's HIDDEN dir: ORK_HIDDEN (refused unless its realpath is under $HOME, so the
    hidden store stays inside the round sandbox's denied home, and refused when its realpath equals, lies inside or
    contains STATE, the sessions dir or the agent-cache root), else <STATE>-hidden for a non-default STATE, else
    ~/.local/share/orkestra-hidden."""
    root = raw_hidden_root()
    env = os.environ.get("ORK_HIDDEN")
    if env:
        home = os.path.realpath(os.path.expanduser("~"))
        real = os.path.realpath(root)
        if real == home or not real.startswith(home.rstrip(os.sep) + os.sep):
            raise Usage(f"ORK_HIDDEN {env!r} must be under $HOME ({home}); the hidden tests must stay inside the "
                        "sandbox's unreadable home")
        for name, other in (("STATE", core.STATE), ("the sessions dir", store.loop_sess()),
                            ("the agent-cache root", raw_cache_root())):
            if path_within(root, other) or path_within(other, root):
                raise Usage(f"ORK_HIDDEN {env!r} ({real}) overlaps {name} {os.path.realpath(other)}; the hidden "
                            "tests would be readable by a round or cut a round off from its own files")
    return root


def sandbox_masks():
    """Realpaths of STATE, the hidden root, the agent-cache root and the sessions dir that exist and lie outside
    $HOME, in that order without duplicates: each becomes an empty tmpfs in round and step sandboxes."""
    home = os.path.realpath(os.path.expanduser("~"))
    prefix = home.rstrip(os.sep) + os.sep
    out = []
    for root in (core.STATE, loop_hidden_root(), loop_cache_root(), store.loop_sess()):
        real = os.path.realpath(root)
        if real in out or not os.path.isdir(real) or real == home or real.startswith(prefix):
            continue
        out.append(real)
    return out


def loop_cache_root():
    """The directory holding L<id>/u<seq> round caches: ORK_AGENT_CACHE (refused when its realpath equals or lies
    inside STATE, the sessions dir or the hidden root), else <STATE>-cache/agent for a non-default STATE, else
    ~/.cache/orkestra/agent."""
    root = raw_cache_root()
    if os.environ.get("ORK_AGENT_CACHE"):
        for name, other in (("STATE", core.STATE), ("the sessions dir", store.loop_sess()),
                            ("the hidden root", raw_hidden_root())):
            if path_within(root, other):
                raise Usage(f"ORK_AGENT_CACHE {os.environ['ORK_AGENT_CACHE']!r} ({os.path.realpath(root)}) lies "
                            f"inside {name} {os.path.realpath(other)}; a round could not use its cache")
    return root


def loop_hidden(lid):
    return os.path.join(loop_hidden_root(), f"L{lid}")


def loop_round_tmp(lid, role, cache):
    return os.path.join(loop_hidden(lid), ".tmp") if role == "red" else cache


BRIDGE_SOCKET_MAX = 108
BRIDGE_SOCKET_NAME = "claude-socks-" + "0" * 16 + ".sock"
TMPDIR_MAX = BRIDGE_SOCKET_MAX - len("/" + BRIDGE_SOCKET_NAME)


def tmpdir_max():
    """The longest TMPDIR in bytes that leaves room for the agent CLI's sandbox bridge socket; ORK_TEST_TMPDIR_MAX
    (digits only) overrides it and is for tests only."""
    v = os.environ.get("ORK_TEST_TMPDIR_MAX", "")
    return int(v) if v.isascii() and v.isdigit() else TMPDIR_MAX


def round_tmp_problem(tmp):
    """None when the round's CLAUDE_CODE_TMPDIR and TMPDIR under tmp leave room for the bridge socket, else the
    refusal text for the first one that is too long."""
    limit = tmpdir_max()
    for name in ("cli", "tmp"):
        p = os.path.join(tmp, name)
        n = len(os.fsencode(p))
        if n > limit:
            return (f"round TMPDIR {p} is {n} bytes; the agent CLI's sandbox bridge socket "
                    f"<TMPDIR>/claude-socks-<16 hex>.sock must fit in {BRIDGE_SOCKET_MAX} bytes, so TMPDIR may be "
                    f"at most {limit}; shorten ORK_AGENT_CACHE, ORK_HIDDEN or ORK_STATE")
    return None


def round_store_overlap(wt, common, ro):
    """Raise Refused when the hidden root equals, lies inside or contains the worktree or the git common dir, or lies
    inside a loop.step_ro_paths entry, or when the agent-cache root equals or lies inside the worktree or the common
    dir: a round could read the hidden tests or lose its own files."""
    hidden, cache = loop_hidden_root(), loop_cache_root()
    for name, other in (("the worktree", wt), ("the git common dir", common)):
        if path_within(hidden, other) or path_within(other, hidden):
            raise Refused(f"ORK_HIDDEN root {os.path.realpath(hidden)} overlaps {name} {os.path.realpath(other)}; "
                          "the hidden tests would be readable by a round or hide its worktree")
    for r in ro:
        if path_within(hidden, r):
            raise Refused(f"ORK_HIDDEN root {os.path.realpath(hidden)} lies inside the loop.step_ro_paths entry "
                          f"{os.path.realpath(r)}; the hidden tests would be readable by a round")
    for name, other in (("the worktree", wt), ("the git common dir", common)):
        if path_within(cache, other):
            raise Refused(f"ORK_AGENT_CACHE root {os.path.realpath(cache)} lies inside {name} "
                          f"{os.path.realpath(other)}")


def owner(lid):
    """The first part of a unit's names: L<id> of its loop, or R for a recheck unit, which has no loop (#432)."""
    return "R" if lid is None else f"L{lid}"


def loop_unit_paths(lid, seq):
    """(D, C, CACHE) of design §4 for unit u<seq> of loop L<id> (owner)."""
    return (os.path.join(os.path.abspath(core.STATE), "loops", owner(lid), f"u{seq}"),
            os.path.join(store.loop_sess(), owner(lid), f"u{seq}"),
            os.path.join(loop_cache_root(), owner(lid), f"u{seq}"))


def fresh_unit_dir(D):
    """Make D, the folder of a new unit, empty. An earlier unit may have left it, after an older ork.db was put back
    (#675): it is renamed away first, which works also when nothing in it can be changed, and then removed as far as it
    can be."""
    aside = f"{D}.old-{secrets.token_hex(4)}"
    try:
        os.rename(D, aside)
    except FileNotFoundError:
        pass
    else:
        shutil.rmtree(aside, ignore_errors=True)
    os.makedirs(D)
