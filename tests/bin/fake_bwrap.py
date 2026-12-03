#!/usr/bin/env python3
"""A stand-in for bubblewrap in ork loop SIM tests. It does not isolate anything: it logs the
argv to $HOME/.fake/log/bwrap.jsonl, applies --clearenv/--setenv/--unsetenv (in order) to the
command's environment and --chdir to its cwd, fails with exit 1 when a --ro-bind or --bind source
is missing (not --ro-bind-try/--bind-try), records every other option and execs the command."""
import os, sys
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fakelib

TWO = {"--setenv", "--bind", "--bind-try", "--ro-bind", "--ro-bind-try", "--dev-bind",
       "--dev-bind-try", "--file", "--bind-data", "--ro-bind-data", "--symlink", "--chmod",
       "--bind-fd", "--ro-bind-fd"}
ONE = {"--unsetenv", "--chdir", "--cap-drop", "--cap-add", "--dev", "--proc", "--tmpfs", "--dir",
       "--remount-ro", "--mqueue", "--uid", "--gid", "--hostname", "--lock-file", "--sync-fd",
       "--info-fd", "--json-status-fd", "--block-fd", "--userns-block-fd", "--seccomp",
       "--add-seccomp-fd", "--exec-label", "--file-label", "--userns", "--userns2", "--pidns",
       "--perms", "--size", "--argv0", "--args", "--overlay-src", "--tmp-overlay", "--ro-overlay"}
THREE = {"--overlay"}


def parse(a):
    opts, i = [], 0
    while i < len(a):
        x = a[i]
        if x == "--":
            return opts, a[i + 1:]
        if not x.startswith("--"):
            return opts, a[i:]
        n = 2 if x in TWO else 1 if x in ONE else 3 if x in THREE else 0
        opts.append([x, *a[i + 1:i + 1 + n]])
        i += 1 + n
    return opts, []


def main(a):
    opts, cmd = parse(a)
    env, cwd, setenv = fakelib.exec_env(), None, {}
    missing = None
    for o in opts:
        if o[0] == "--clearenv":
            env.clear()
        elif o[0] == "--setenv":
            env[o[1]] = setenv[o[1]] = o[2]
        elif o[0] == "--unsetenv":
            env.pop(o[1], None)
        elif o[0] == "--chdir":
            cwd = o[1]
        elif o[0] in ("--ro-bind", "--bind") and missing is None and not os.path.exists(o[1]):
            missing = o[1]
    fakelib.log("bwrap", options=opts, setenv=setenv, child_env=env, chdir=cwd, command=cmd)
    if missing is not None:
        print(f"bwrap: Can't find source path {missing}: No such file or directory", file=sys.stderr)
        return 1
    if not cmd:
        print("bwrap: No command specified", file=sys.stderr)
        return 1
    if cwd:
        try:
            os.chdir(cwd)
        except OSError as e:
            print(f"bwrap: Can't chdir to {cwd}: {e.strerror}", file=sys.stderr)
            return 1
    try:
        os.execvpe(cmd[0], cmd, env)
    except OSError as e:
        print(f"bwrap: execvp {cmd[0]}: {e.strerror}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
