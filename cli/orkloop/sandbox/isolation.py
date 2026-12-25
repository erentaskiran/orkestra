"""Sandbox argv and git hardening for ork loop units (specs/ork-loop/design.md §7.2, §7.3, §7.6).
Standard library only; every function takes its paths as arguments."""
import hashlib
import os
import stat
import subprocess


STEP_KINDS = ("setup", "suite", "hidden", "mutation", "proofs")
WRITABLE_ROLES = ("red", "green", "brief")
GIT_HASH_PREFIXES = ("core.", "include", "filter.", "diff.", "merge.")


def _expand(p, home):
    """Expand a leading `~` against the sandbox HOME (design §13 loop.step_ro_paths values use it)."""
    if p == "~" or p.startswith("~/"):
        return home + p[1:]
    return p


def _common_head(bwrap):
    """Namespace and capability flags shared by the step and round sandboxes (§7.3, §7.6)."""
    return [bwrap, "--die-with-parent", "--new-session", "--unshare-pid", "--unshare-ipc",
            "--unshare-uts", "--unshare-cgroup-try", "--cap-drop", "ALL"]


def nested_bwrap_argv(bwrap):
    """A bwrap inside the namespaces and dropped capabilities of a round, as Claude Code's Bash sandbox starts one."""
    return [*_common_head(bwrap), "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--",
            bwrap, "--ro-bind", "/", "/", "--dev", "/dev", "--unshare-user", "--unshare-pid", "--", "true"]


def _base_mounts(home):
    """Read-only root with private /dev, /proc and tmpfs /tmp, /run and $HOME (§7.3, §7.6)."""
    return ["--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/tmp",
            "--tmpfs", "/run", "--tmpfs", home]


def _masked_mounts(home, masks):
    """The base mounts followed by one `--tmpfs <path>` per mask, in order, before any explicit bind."""
    argv = _base_mounts(home)
    for m in masks:
        argv += ["--tmpfs", m]
    return argv


def step_bwrap_argv(kind, trial, *, home, git_common, ro_paths, path, pkg, junit_dir=None, trial2=None,
                    masks=(), bwrap='bwrap') -> list[str]:
    """Step sandbox argv (design §7.3), ending in `--chdir <dir> -- sh -c`; the caller appends the command.
    Each path in `masks` becomes an empty `--tmpfs` right after the base mounts, before every bind. TMPDIR is in the
    tree the step works on, but for proofs, which can write nowhere in it, it is the sandbox's own /tmp."""
    if kind not in STEP_KINDS:
        raise ValueError(f"unknown step kind {kind!r}")
    if kind == "mutation" and not trial2:
        raise ValueError("mutation step needs trial2")
    work = trial2 if kind == "mutation" else trial
    argv = _common_head(bwrap)
    if kind != "setup":
        argv.append("--unshare-net")
    argv.append("--clearenv")
    path = ":".join(_expand(p, home) for p in path.split(":"))
    for k, v in (("PATH", path), ("HOME", home), ("LANG", "C.UTF-8"),
                 ("TMPDIR", "/tmp" if kind == "proofs" else os.path.join(work, ".ork-tmp")),
                 ("PIP_CACHE_DIR", os.path.join(pkg, "pip")), ("UV_CACHE_DIR", os.path.join(pkg, "uv")),
                 ("npm_config_cache", os.path.join(pkg, "npm")), ("UV_LINK_MODE", "copy")):
        argv += ["--setenv", k, v]
    argv += _masked_mounts(home, masks)
    if kind == "setup":
        argv += ["--ro-bind-try", "/run/systemd/resolve", "/run/systemd/resolve"]
    for p in ro_paths:
        p = _expand(p, home)
        argv += ["--ro-bind-try", p, p]
    argv += ["--ro-bind", git_common, git_common]
    if kind == "setup":
        argv += ["--bind", trial, trial, "--bind", pkg, pkg]
    elif kind in ("suite", "hidden"):
        tmp = os.path.join(trial, ".ork-tmp")
        argv += ["--ro-bind", trial, trial, "--bind", tmp, tmp]
        if junit_dir:
            argv += ["--bind", junit_dir, junit_dir]
        cache = os.path.join(trial, ".pytest_cache")
        argv += ["--bind", cache, cache]
    elif kind == "mutation":
        argv += ["--bind", trial2, trial2]
    else:
        argv += ["--ro-bind", trial, trial]
    return argv + ["--chdir", work, "--", "sh", "-c"]


def round_bwrap_argv(role, worktree, *, home, git_common, ro_paths, claude_paths, cache, config_dir,
                     hidden_dir=None, env: dict, masks=(), bwrap='bwrap') -> list[str]:
    """Round sandbox argv (design §7.6), ending in `--chdir <worktree>`; the caller appends `--` and the CLI argv.
    Each path in `masks` becomes an empty `--tmpfs` right after the base mounts, before every bind."""
    if role == "red" and not hidden_dir:
        raise ValueError("red round needs hidden_dir")
    argv = _common_head(bwrap) + ["--clearenv"]
    for k, v in env.items():
        argv += ["--setenv", k, v]
    argv += _masked_mounts(home, masks)
    argv += ["--ro-bind-try", "/run/systemd/resolve", "/run/systemd/resolve"]
    for p in claude_paths:
        p = _expand(p, home)
        argv += ["--ro-bind", p, p]
    for p in ro_paths:
        p = _expand(p, home)
        argv += ["--ro-bind-try", p, p]
    argv += ["--ro-bind", git_common, git_common]
    argv += ["--bind" if role in WRITABLE_ROLES else "--ro-bind", worktree, worktree]
    argv += ["--bind", cache, cache, "--bind", config_dir, config_dir]
    if role == "red":
        argv += ["--bind", hidden_dir, hidden_dir]
    return argv + ["--chdir", worktree]


def git_safe_args() -> list[str]:
    """Global options for every ork git call on a loop repo: hooks and fsmonitor off (design §7.2)."""
    return ["-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false"]


def git_config_hash(common_dir, git='git') -> str:
    """Design §7.2: sha256 of <common dir>/hooks/ and the local core.*, include*, filter.*, diff.*, merge.* values."""
    h = hashlib.sha256()
    hooks = os.path.join(common_dir, "hooks")
    h.update(b"hooks\0")
    if os.path.isdir(hooks):
        entries = []
        for root, dirs, files in os.walk(hooks):
            for name in dirs + files:
                full = os.path.join(root, name)
                entries.append((os.path.relpath(full, hooks), full))
        for rel, full in sorted(entries):
            st = os.lstat(full)
            if stat.S_ISLNK(st.st_mode):
                data, kind = os.readlink(full).encode(), b"l"
            elif stat.S_ISREG(st.st_mode):
                with open(full, "rb") as f:
                    data = f.read()
                kind = b"x" if st.st_mode & 0o111 else b"f"
            else:
                data, kind = b"", b"d"
            h.update(rel.encode() + b"\0" + kind + b"\0" + hashlib.sha256(data).hexdigest().encode() + b"\0")
    elif os.path.lexists(hooks):
        h.update(b"not-a-dir\0")
    h.update(b"config\0")
    out = subprocess.run([git, *git_safe_args(), "--git-dir", common_dir, "config", "--local", "--includes",
                          "--list", "-z"], capture_output=True, check=True).stdout
    for entry in out.split(b"\0"):
        key = entry.split(b"\n", 1)[0].decode("utf-8", "surrogateescape").lower()
        if entry and key.startswith(GIT_HASH_PREFIXES):
            h.update(entry + b"\0")
    return h.hexdigest()


def worktree_pointer_ok(worktree, common_dir) -> bool:
    """Design §7.2: True when <worktree>/.git is a file pointing to <common>/worktrees/<name>, which points back."""
    dotgit = os.path.join(worktree, ".git")
    try:
        if not stat.S_ISREG(os.lstat(dotgit).st_mode):
            return False
        with open(dotgit, encoding="utf-8") as f:
            line = f.read().strip()
        if not line.startswith("gitdir:") or "\n" in line:
            return False
        target = line[len("gitdir:"):].strip()
        target = os.path.realpath(os.path.join(worktree, target))
        if os.path.dirname(target) != os.path.join(os.path.realpath(common_dir), "worktrees"):
            return False
        with open(os.path.join(target, "gitdir"), encoding="utf-8") as f:
            back = f.read().strip()
        return os.path.realpath(os.path.join(target, back)) == os.path.realpath(dotgit)
    except (OSError, UnicodeDecodeError):
        return False
