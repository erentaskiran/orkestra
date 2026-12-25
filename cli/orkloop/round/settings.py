"""The Claude Code settings of a round: denied commands, writable paths."""
import os
import shlex
import sys

from . import collect, dirs, launch
from ..loop import store
from ..sandbox import check
from ..state import core
from ..step import steps


ORK_BASH_DENY = ("Bash(ork:*)",
                 *(f"Bash({run}{path}*)" for run in ("", "python3 ", "python3 -I ")
                   for path in ("ork.py", "./ork.py", "cli/ork.py", "./cli/ork.py", "scripts/ork.py", "./scripts/ork.py",
                                "skills/orkestra/scripts/ork.py", "./skills/orkestra/scripts/ork.py", "/*/ork.py")))
TMP_DIRS = ("/tmp", "/var/tmp", "/dev/shm")


def tmp_denies(paths):
    """The Read deny rules for /tmp, /var/tmp and /dev/shm, minus the rule of each dir that one of paths equals or
    lies under: a round must be able to read its own worktree, git dir and cache wherever they are."""
    real = [os.path.realpath(p) for p in paths]
    rules = []
    for d in TMP_DIRS:
        root = os.path.realpath(d)
        if not any(p == root or p.startswith(root.rstrip(os.sep) + os.sep) for p in real):
            rules.append(f"Read(/{d}/**)")
    return rules


def protected_dirs(wt, globs, have):
    """Directories a protected glob names as a whole (`<dir>/**` or `<dir>/`) that exist in wt and are not
    symlinks, as `wt/<dir>` paths not already in have."""
    out = []
    for g in globs:
        g = g.strip()
        g = g[1:] if g.startswith("/") else g
        part = g[:-3] if g.endswith("/**") else g[:-1] if g.endswith("/") else ""
        if not part or any(ch in part for ch in "*?["):
            continue
        entry = f"{wt}/{part}"
        if os.path.isdir(entry) and not os.path.islink(entry) and entry not in have and entry not in out:
            out.append(entry)
    return out


def loop_settings(c, loop, cfg, role, wt, tmp, C, unit, token, weaker=None):
    """C/settings.json of design §7.1 with its role variants. tmp is the round's CACHE (red: HIDDEN/L<id>/.tmp).
    Permission rules mark an absolute path with `//`. CLAUDE_CODE_SUBPROCESS_ENV_SCRUB makes Claude Code 2.1.335
    ignore --permission-mode (default mode) and autoAllowBashIfSandboxed, so the allow rules say what a round may
    do: sandboxed Bash in every role (the deny rules still win), Edit and Write where the sandbox lets Bash write: tmp,
    the worktree for red and green, its hidden dir for red (#527: a refused Write fails the round, and a review writes
    its probes to tmp). The PreCompact hook touches tmp/COMPACTED first (D13: inside
    the round sandbox STATE does not exist, so `loop event` fails there; loop_collect reads the marker). weaker:
    set sandbox.enableWeakerNestedSandbox (design §7.6); None takes it from the last `runner --check`."""
    lid, state, sess = loop["id"], os.path.abspath(core.STATE), store.loop_sess()
    own_hidden = dirs.loop_hidden(lid)
    hidden_root = os.path.dirname(own_hidden)
    common = steps.loop_common(c, loop)
    ro = [os.path.expanduser(p.strip()) for p in cfg["loop.step_ro_paths"].split(",") if p.strip()]
    dirs.round_store_overlap(wt, common, ro)
    others = [r["wt"] for r in c.execute("SELECT a.wt FROM loops l JOIN attempts a ON a.id=l.attempt WHERE l.id!=?"
                                         " AND l.state NOT IN ('done','cancelled') AND a.wt IS NOT NULL", (lid,))]
    if role == "red":
        hidden = [f"Read(/{os.path.join(hidden_root, n)}/**)" for n in sorted(os.listdir(hidden_root))
                  if n != f"L{lid}"] if os.path.isdir(hidden_root) else []
    else:
        hidden = [f"Read(/{hidden_root}/**)"]
    mem = cfg.get("memory.root", "unset")
    deny = [f"Read(/{state}/**)", *hidden, f"Read(/{sess}/**)", "Read(~/.claude/**)", "Read(~/.config/**)",
            "Read(~/.ssh/**)", "Read(~/.gnupg/**)", "Read(~/.git-credentials)", "Read(~/.netrc)",
            *([f"Read(/{os.path.expanduser(mem)}/**)"] if mem not in ("", "unset") else []),
            *(f"Read(/{w}/**)" for w in others),
            f"Edit(/{wt}/.git)", f"Write(/{wt}/.git)", f"Edit(/{wt}/.claude/**)", f"Write(/{wt}/.claude/**)",
            f"Edit(/{wt}/CLAUDE.local.md)", f"Write(/{wt}/CLAUDE.local.md)", f"Edit(/{wt}/.mcp.json)",
            f"Write(/{wt}/.mcp.json)", *ORK_BASH_DENY, "Bash(git commit:*)", "Bash(git push:*)", "Bash(git config:*)",
            "WebFetch", "WebSearch"]
    allow_read, allow_write = [wt, common, tmp, C, *ro], [wt, tmp]
    deny_write = [f"{wt}/.git", f"{wt}/.claude", f"{wt}/CLAUDE.local.md", f"{wt}/.mcp.json"]
    if role == "red":
        allow_read.append(own_hidden)
        allow_write.append(own_hidden)
    elif role == "green":
        globs = [x.strip() for x in cfg["loop.protected_globs"].split(",")]
        for g in globs:
            if g:
                deny += [f"Edit({g})", f"Write({g})"]
        deny_write = deny_write + protected_dirs(wt, globs, deny_write)
    elif role not in launch.LOOP_WRITE_ROLES:
        deny += [f"Edit(/{wt}/**)", f"Write(/{wt}/**)"]
        allow_write = [tmp]
    deny += tmp_denies(allow_read)
    allow = ["Bash", *(f"Edit(/{p}/**)" for p in allow_write)]
    ork_cmd = f"{shlex.quote(sys.executable)} {shlex.quote(core.ORK_SCRIPT)}"
    hook = (f"touch {shlex.quote(os.path.join(tmp, collect.COMPACTED))}; "
            f"env ORK_STATE={shlex.quote(state)} {ork_cmd} loop event {unit} compacted --token {token}")
    home = os.path.realpath(os.path.expanduser("~"))
    outside = [] if os.path.realpath(hidden_root).startswith(home.rstrip(os.sep) + os.sep) else [hidden_root]
    sandbox = {"enabled": True, "failIfUnavailable": True, "allowUnsandboxedCommands": False,
               "autoAllowBashIfSandboxed": True,
               "network": {"allowedDomains": [], "allowUnixSockets": [], "allowAllUnixSockets": False},
               "filesystem": {"denyRead": ["~", "/tmp", "/var/tmp", "/dev/shm", "/run/user", state, *outside],
                              "allowRead": allow_read, "allowWrite": allow_write,
                              "denyWrite": deny_write}}
    if weaker is None:
        weaker = bool((check.load() or {}).get("enableWeakerNestedSandbox"))
    if weaker:
        sandbox["enableWeakerNestedSandbox"] = True
    return {"sandbox": sandbox, "permissions": {"deny": deny, "allow": allow},
            "hooks": {"PreCompact": [{"hooks": [{"type": "command", "command": hook}]}]}}
