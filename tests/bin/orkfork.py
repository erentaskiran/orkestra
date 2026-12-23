"""Run ork.py in a child forked from a prepared process, for the test helpers (#332).

run(argv, env, timeout) answers like subprocess.run([sys.executable, ORK, *argv], env=env, capture_output=True,
text=True, timeout=timeout). The first call starts `orkfork.py --serve ORK`, one server per test process, which has
ork's standard library modules loaded and its code compiled; each call is a child forked from it that runs ork.py as
__main__ from the start. With code=TEXT the child runs that Python text instead, like `python3 -I -c TEXT ARGV`; the
text can import ork. ORK_TEST_SPAWN=1, a call with other start-up variables than the server's, and a system without
pidfd use a cold start. The server ends at end of file on its stdin, that is when the test process dies, and takes a
running call with it. In a call subprocess.Popen is ForkPopen, which forks for the doubles of the tests (#344). What a
call starts detached, the server starts for it, so that a loop step is a fork down to `ork.py loop step`."""
import _locale
import contextlib
import fcntl
import gc
import json
import os
import select
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
from _frozen_importlib_external import SourceFileLoader, spec_from_file_location

HERE = os.path.dirname(os.path.realpath(__file__))
GH = os.path.join(os.path.dirname(HERE), "fake_gh.py")
LIBRARY = sys.path[1:]
ORK = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts", "ork.py")
PRELOAD = ("argparse", "ast", "base64", "calendar", "contextlib", "datetime", "errno", "fcntl", "fnmatch", "glob",
           "hashlib", "hmac", "http.client", "io", "posixpath", "pwd", "random", "re", "secrets", "shlex", "socket",
           "sqlite3", "ssl", "stat", "string", "unicodedata", "urllib.error", "urllib.parse", "urllib.request", "uuid",
           "xml.etree.ElementTree", "zoneinfo")
SETUP_FAILED = 70
FLUSH_FAILED = 120
STOP_WAIT = 5
LAST_LAUNCH_WAIT = 1
WRAPPER = ('ulimit -c 0; D="$1"; W="$2"; TO="$3"; T="$4"; shift 4; cd "$W" && '
           '"$TO" --kill-after=30s "$T" "$@" <"$D/prompt.txt" >"$D/out.json" 2>"$D/err.log"; r=$?; '
           'C={cgroup}"$(cut -d: -f3 /proc/self/cgroup)"; cat "$C/memory.peak" >"$D/peak" 2>/dev/null; '
           'cat "$C/memory.max" "$C/memory.events" >"$D/memory" 2>/dev/null; '
           'echo $r >"$D/rc"')
COERCION = {"LC_CTYPE": "C.UTF-8"}
UTF8 = ({}, COERCION, {"LANG": "C.UTF-8"})
C_LOCALES = ("C", "POSIX", "C.UTF-8", "C.utf8", "UTF-8")


def startup_vars(env):
    """The variables that act only when an interpreter starts."""
    return {k: v for k, v in env.items() if k in ("LANG", "LANGUAGE") or k.startswith(("LC_", "PYTHON"))}


def first_env():
    """The environment this process was started with, before Python's locale coercion (PEP 538)."""
    try:
        with open("/proc/self/environ", "rb") as f:
            return dict(x.split("=", 1) for x in os.fsdecode(f.read()).split("\0") if "=" in x)
    except OSError:
        return dict(os.environ)


STARTED = startup_vars(first_env())
COERCED = {k: v for k, v in startup_vars(os.environ).items() if k not in STARTED}
kept = []
used = False
launch = None


class Client:
    """The test process's side: one server at most, calls one after another."""

    def __init__(self):
        self.forget()

    def forget(self):
        """Start from nothing, in a new process also after a fork: close copied pipe ends, signal nobody."""
        server = getattr(self, "server", None)
        for pipe in (server.stdin, server.stdout) if server else ():
            pipe.close()
        self.lock, self.server, self.startup = threading.Lock(), None, None

    def cold(self, env):
        if os.environ.get("ORK_TEST_SPAWN") == "1" or not hasattr(os, "pidfd_open"):
            return True
        alive = self.server is not None and self.server.poll() is None
        return startup_vars(env) != (self.startup if alive else startup_vars(os.environ))

    def start(self):
        if self.server is not None and self.server.poll() is not None:
            self.stop()
        if self.server is None:
            self.startup = startup_vars(os.environ)
            self.server = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--serve", ORK], bufsize=0,
                                           stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        return self.server

    def stop(self):
        """End the server; it kills a running call first."""
        server, self.server = self.server, None
        if server is None:
            return
        server.stdin.close()
        try:
            server.wait(STOP_WAIT)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()
        server.stdout.close()

    def ask(self, request, timeout):
        """Send one request and wait for its answer: the exit code, or None after timeout seconds."""
        server = self.start()
        line, rest = b"", memoryview(json.dumps(request).encode() + b"\n")
        try:
            while rest:
                rest = rest[os.write(server.stdin.fileno(), rest):]
            end = None if timeout is None else time.monotonic() + timeout
            poll = select.poll()
            poll.register(server.stdout.fileno(), select.POLLIN)
            while not line.endswith(b"\n"):
                left = None if end is None else max(0, end - time.monotonic()) * 1000
                if not poll.poll(left):
                    self.stop()
                    return None
                part = os.read(server.stdout.fileno(), 65536)
                if not part:
                    raise RuntimeError("the ork fork server ended during a call")
                line += part
            return json.loads(line)["rc"]
        except (BrokenPipeError, ValueError, KeyError) as e:
            self.stop()
            raise RuntimeError(f"the ork fork server gave no answer: {type(e).__name__}: {e}") from e
        except BaseException:
            self.stop()
            raise

    def run(self, argv, env, timeout=None, code=None):
        """ork.py with argv; with code, this Python text, which sees argv as sys.argv[1:]."""
        cmd = [sys.executable, ORK, *argv] if code is None else [sys.executable, "-I", "-c", code, *argv]
        sys.audit("orkfork.run")
        with self.lock:
            if not self.cold(env):
                d = tempfile.mkdtemp(prefix="orkfork-")
                try:
                    paths = [os.path.join(d, name) for name in ("out", "err")]
                    for path in paths:
                        open(path, "w").close()
                    rc = self.ask({"argv": list(argv), "env": dict(env), "cwd": os.getcwd(), "code": code,
                                   "out": paths[0], "err": paths[1]}, timeout)
                    texts = []
                    for path in paths:
                        with open(path) as f:
                            texts.append(f.read())
                finally:
                    shutil.rmtree(d, ignore_errors=True)
                if rc is None:
                    raise subprocess.TimeoutExpired(cmd, timeout, *texts)
                return subprocess.CompletedProcess(cmd, rc, *texts)
        return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=timeout)


class KeptLoader(SourceFileLoader):
    """A source loader that takes the code the server has compiled."""
    kept = {}

    def get_code(self, fullname):
        return self.kept.get(self.path) or super().get_code(fullname)


class KeptFinder:
    """Finds ork, orkloop and its modules and the doubles' fakelib, for the files whose code is kept."""

    def __init__(self, scripts):
        self.ork, self.package = os.path.join(scripts, "ork.py"), os.path.join(scripts, "orkloop")

    def find_spec(self, name, path=None, target=None):
        if name == "ork":
            file, where = self.ork, None
        elif name == "fakelib":
            file, where = os.path.join(HERE, "fakelib.py"), None
        elif name.split(".")[0] == "orkloop":
            base = os.path.join(self.package, *name.split(".")[1:])
            file, where = os.path.join(base, "__init__.py"), [base]
            if file not in KeptLoader.kept:
                file, where = base + ".py", None
        else:
            return None
        if file not in KeptLoader.kept:
            return None
        return spec_from_file_location(name, file, loader=KeptLoader(name, file), submodule_search_locations=where)


def exec_strings(args, env):
    """args and env as the text an exec would hand over, or None when it would refuse them."""
    if not isinstance(args, (list, tuple)) or not args:
        return None
    try:
        args = [os.fsdecode(os.fsencode(a)) for a in args]
        env = {os.fsdecode(os.fsencode(k)): os.fsdecode(os.fsencode(v)) for k, v in env.items()}
    except (AttributeError, TypeError, ValueError):
        return None
    if any("\0" in x for x in (*args, *env, *env.values())) or any("=" in k for k in env):
        return None
    return args, env


def fork_target(args, env):
    """(script, its sys.argv, its environment) when args start a double or ork.py, (wrapper, its arguments, its
    environment) when they are the loop's wrapper, else None. ork.py stays a cold start in a process that has run ork:
    SQLite does not survive a fork of a process that has had ork.db open."""
    if args[0] == sys.executable and args[1:2] == [ORK]:
        return None if used else (ORK, args[1:], env)
    if args[:2] == ["env", "-i"]:
        return wrapper_target(args)
    path = args[0]
    if not os.path.isabs(path) or not os.access(path, os.X_OK):
        return None
    script = os.path.realpath(path)
    name = os.path.basename(script)
    is_double = script == GH or os.path.dirname(script) == HERE and name.startswith("fake_") and name.endswith(".py")
    return (script, args, env) if is_double else None


def wrapper_target(args):
    """fork_target for `env -i K=V ... sh -c <WRAPPER with a quoted cgroup path> sh D W TO T argv...` with a W that can
    be entered. Any other text is None, so that a change of the wrapper is not hidden by wrapper()."""
    at = 2
    while at < len(args) and args[at].find("=") > 0 and not args[at].startswith("-"):
        at += 1
    if args[at:at + 2] != ["sh", "-c"] or args[at + 3:at + 4] != ["sh"] or len(args) < at + 8:
        return None
    text, words = args[at + 2], args[at + 4:]
    head, tail = WRAPPER.split("{cgroup}")
    quoted = text[len(head):len(text) - len(tail)]
    try:
        cgroup = "".join(shlex.split(quoted))
    except ValueError:
        return None
    if text != head + shlex.quote(cgroup) + tail or not enterable(words[1]):
        return None
    return wrapper, [cgroup, *words], dict(a.split("=", 1) for a in args[2:at])


def enterable(path):
    return os.path.isdir(path) and os.access(path, os.X_OK)


def same_start(env):
    """Whether an interpreter started with env would come up like this one."""
    return startup_vars(env) in (STARTED, STARTED | COERCED, *UTF8) and not any(k.startswith("PYTHON") for k in STARTED)


class ForkPopen(subprocess.Popen):
    """subprocess.Popen that forks for a double, the loop's wrapper and ork.py instead of starting them. The child is a
    child of the caller with the session, directory, environment and descriptors it asked for, as after an exec. What a
    fork cannot give is a real start. What nobody waits for (is_launch) is started by the server; the child then only
    asks for that."""

    def _execute_child(self, args, executable, preexec_fn, close_fds, pass_fds, cwd, env, startupinfo, creationflags,
                       shell, p2cread, p2cwrite, c2pread, c2pwrite, errread, errwrite, restore_signals, gid, gids, uid,
                       umask, start_new_session, *rest):
        plain = (close_fds and not (shell or executable or preexec_fn or pass_fds)
                 and gid is None and gids is None and uid is None and umask == -1 and all(x == -1 for x in rest)
                 and threading.active_count() == 1
                 and (cwd is None or enterable(cwd)))
        words = exec_strings(args, os.environ if env is None else env) if plain else None
        target = fork_target(*words) if words else None
        if target is None or not same_start(target[2]):
            return super()._execute_child(
                args, executable, preexec_fn, close_fds, pass_fds, cwd, env, startupinfo, creationflags, shell, p2cread,
                p2cwrite, c2pread, c2pwrite, errread, errwrite, restore_signals, gid, gids, uid, umask,
                start_new_session, *rest)
        for stream in (sys.stdout, sys.stderr):
            with contextlib.suppress(AttributeError, OSError, ValueError):
                stream.flush()
        ready, held = os.pipe()
        try:
            mask = signal.pthread_sigmask(signal.SIG_BLOCK, signal.valid_signals())
            try:
                self.pid = os.fork()
                if self.pid == 0:
                    fds = p2cread, c2pwrite, errwrite
                    if start_new_session and target[0] is not wrapper and is_launch(*fds):
                        live(ask_launch, *target, cwd, errwrite)
                    live(forked_child, *target, cwd, start_new_session, fds, mask)
                self._child_created = True
            finally:
                os.close(held)
                signal.pthread_sigmask(signal.SIG_SETMASK, mask)
            self._close_pipe_fds(p2cread, p2cwrite, c2pread, c2pwrite, errread, errwrite)
            os.read(ready, 1)
        finally:
            os.close(ready)


def is_launch(stdin, stdout, stderr):
    """Whether a start in a session of its own with these descriptors is one that nobody waits for, like
    units.loop_spawn: nothing to read, and one regular file for both outputs."""
    if launch is None or -1 in (stdout, stderr):
        return False
    out = os.fstat(stdout)
    return (stat.S_ISREG(out.st_mode) and os.path.samestat(out, os.fstat(stderr))
            and os.path.samestat(os.fstat(0 if stdin == -1 else stdin), os.stat(os.devnull)))


def ask_launch(script, argv, env, cwd, log):
    """The child of ForkPopen for a launch: ask the server for it. The caller waits for the end of this process, so the
    server has the name before the call ends. The request goes through a file, because an environment can be longer than
    what a pipe takes in one piece."""
    fd, path = tempfile.mkstemp(prefix="orkfork-")
    with open(fd, "w") as f:
        json.dump({"script": script, "argv": argv, "env": env, "cwd": os.path.join(os.getcwd(), cwd or "."),
                   "log": os.readlink(f"/proc/self/fd/{log}")}, f)
    os.write(launch, os.fsencode(path) + b"\n")
    return 0


def start_launches(launches):
    """Start in the server what ork calls have asked for; False at the end of the pipe."""
    names = os.read(launches, 65536)
    for path in names.splitlines():
        pid = os.fork()
        if pid == 0:
            live(launched, path)
        os.waitpid(pid, 0)
    return bool(names)


def launched(path):
    """The child of the server for one launch. Its own child runs the script, so that init takes that over."""
    if os.fork():
        return 0
    with open(path) as f:
        request = json.load(f)
    os.unlink(path)
    log = os.open(request["log"], os.O_WRONLY | os.O_APPEND)
    fds = os.open(os.devnull, os.O_RDONLY), log, log
    sys.meta_path.insert(0, KeptFinder(os.path.dirname(ORK)))
    return forked_child(request["script"], request["argv"], request["env"], request["cwd"], True, fds,
                        signal.pthread_sigmask(signal.SIG_BLOCK, ()))


def live(child, *args):
    """The whole life of a forked process: run child(*args) and leave with the exit code it returns. This never
    returns, so nothing the parent holds is finalized here."""
    code = SETUP_FAILED
    try:
        code = child(*args)
    except BaseException as e:
        os.write(2, f"orkfork: {type(e).__name__}: {e}\n".encode())
    finally:
        os._exit(code & 0xFF)


def forked_child(script, argv, env, cwd, new_session, fds, mask):
    """The child of ForkPopen; its exit code. What the caller holds stays referenced, so that nothing of it is
    finalized here; what an exec would have ended is ended. The caller waits until its descriptors are closed."""
    import atexit
    global launch
    launch = None
    gc.freeze()
    if new_session:
        os.setsid()
    reset_signals()
    fds = [fd if fd == -1 or fd > 2 else fcntl.fcntl(fd, fcntl.F_DUPFD, 3) for fd in fds]
    for target, fd in enumerate(fds):
        if fd != -1:
            os.dup2(fd, target)
    for fd in map(int, os.listdir("/proc/self/fd")):
        if fd > 2:
            os.closerange(fd, fd + 1)
    signal.pthread_sigmask(signal.SIG_SETMASK, mask)
    kept.append((subprocess._active, sys.excepthook))
    subprocess._active, sys.excepthook = [], sys.__excepthook__
    atexit._clear()
    started = startup_vars(env)
    added = COERCION if not started else COERCED if started == STARTED else {}
    os.environ.clear()
    os.environ.update({**env, **added})
    sys.start_env = env
    tempfile.tempdir = None
    time.tzset()
    with contextlib.suppress(_locale.Error):
        _locale.setlocale(_locale.LC_CTYPE, "")
    in_c = _locale.setlocale(_locale.LC_CTYPE) in C_LOCALES
    encoding, errors = ("utf-8", "surrogateescape") if in_c else (sys.__stdout__.encoding, "strict")
    if cwd is not None:
        os.chdir(cwd)
    kept.append({n: sys.modules.pop(n) for n in list(sys.modules)
                 if n == "__main__" or n.startswith("fake") or of_ork(n)})
    if script is wrapper:
        return wrapper(*argv)
    sys.path[:] = [os.path.dirname(script), *LIBRARY]
    sys.dont_write_bytecode = bool(sys.flags.dont_write_bytecode)
    return run_child(script, argv, None, [("stdin", (encoding, errors)), ("stdout", (encoding, errors)),
                                          ("stderr", (encoding, "backslashreplace"))])


def wrapper(cgroup, d, cwd, timeout_bin, limit, *argv):
    """What WRAPPER does, in a forked process, so that the step behind it is a fork too; its exit code."""
    import resource
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.chdir(cwd)
    code = 1
    try:
        with (open(f"{d}/prompt.txt", "rb") as prompt, open(f"{d}/out.json", "wb") as out,
              open(f"{d}/err.log", "wb") as err):
            try:
                code = ForkPopen([timeout_bin, "--kill-after=30s", limit, *argv], env=sys.start_env, stdin=prompt,
                                 stdout=out, stderr=err).wait()
            except OSError as e:
                err.write(f"sh: {timeout_bin}: {e.strerror}\n".encode(errors="surrogateescape"))
                code = 127 if isinstance(e, FileNotFoundError) else 126
    except OSError as e:
        os.write(2, f"sh: {e.filename}: {e.strerror}\n".encode(errors="surrogateescape"))
    with open("/proc/self/cgroup") as f:
        cgroup += "\n".join(line.split(":")[2] for line in f.read().splitlines())
    for name, sources in (("peak", ("memory.peak",)), ("memory", ("memory.max", "memory.events"))):
        with open(f"{d}/{name}", "wb") as out:
            for source in sources:
                with contextlib.suppress(OSError), open(f"{cgroup}/{source}", "rb") as f:
                    out.write(f.read())
    with open(f"{d}/rc", "w") as f:
        f.write(f"{code if code >= 0 else 128 - code}\n")
    return 0


def reset_signals():
    """The signal handlers of a new interpreter: what the caller ignores stays ignored, what it handles does not."""
    signal.set_wakeup_fd(-1)
    for number in signal.valid_signals():
        handler = signal.getsignal(number)
        if number in (signal.SIGPIPE, signal.SIGXFSZ):
            new = signal.SIG_IGN
        elif number == signal.SIGINT and handler != signal.SIG_IGN:
            new = signal.default_int_handler
        elif callable(handler):
            new = signal.SIG_DFL
        else:
            continue
        kept.append(handler)
        signal.signal(number, new)


def run_child(script, argv, text, formats):
    """Run script, or text, as the program of this forked process, on new streams over descriptors 0 to 2; its exit
    code."""
    global used
    used = used or text is not None or script == ORK
    kept.append((sys.stdin, sys.stdout, sys.stderr, sys.__stdin__, sys.__stdout__, sys.__stderr__))
    for fd, (name, (encoding, errors)) in enumerate(formats):
        stream = open(fd, "w" if fd else "r", encoding=encoding, errors=errors, closefd=False,
                      buffering=1 if fd == 2 else -1)
        setattr(sys, name, stream)
        setattr(sys, f"__{name}__", stream)
    sys.argv = argv
    subprocess.Popen = ForkPopen
    code, interrupted = run_main(script, text)
    code = finish(code)
    if interrupted:
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGINT)
    return code


def refresh(ork, seen):
    """Load the code of ork.py, all files of orkloop and the doubles: from __pycache__ when a file is new here, compiled when
    it changed or was broken. Drop what is gone, unreadable or broken."""
    package = os.path.join(os.path.dirname(ork), "orkloop")
    files = [ork] + sorted(os.path.join(d, n) for d, _, names in os.walk(package) for n in names if n.endswith(".py"))
    files += [os.path.join(HERE, n) for n in sorted(os.listdir(HERE)) if n.startswith("fake") and n.endswith(".py")]
    files.append(GH)
    for path in set(seen) - set(files):
        del seen[path]
        KeptLoader.kept.pop(path, None)
    for path in files:
        try:
            st = os.stat(path)
            mark = (st.st_mtime_ns, st.st_size)
            if path not in seen:
                KeptLoader.kept[path] = SourceFileLoader("kept", path).get_code("kept")
            elif seen[path] != mark:
                with open(path, "rb") as f:
                    KeptLoader.kept[path] = compile(f.read(), path, "exec", dont_inherit=True)
            seen[path] = mark
        except (OSError, SyntaxError, ValueError):
            seen[path] = None
            KeptLoader.kept.pop(path, None)


def run_main(script, text=None):
    """Run script, or text, as __main__; (exit code, whether to leave by SIGINT)."""
    main = types.ModuleType("__main__")
    main.__builtins__ = __builtins__
    if text is None:
        main.__file__ = sys.argv[0]
    sys.modules["__main__"] = main
    try:
        code = KeptLoader.kept.get(script) if text is None else compile(text, "<string>", "exec", dont_inherit=True)
        if code is None:
            with open(script, "rb") as f:
                code = compile(f.read(), script, "exec", dont_inherit=True)
        exec(code, main.__dict__)
    except SystemExit as e:
        if e.code is None or isinstance(e.code, int):
            return e.code or 0, False
        print(e.code, file=sys.stderr)
        return 1, False
    except BaseException as e:
        e = e.with_traceback(e.__traceback__.tb_next)
        sys.excepthook(type(e), e, e.__traceback__)
        return 1, isinstance(e, KeyboardInterrupt)
    return 0, False


def of_ork(name):
    """Whether a module is ork, orkloop or a module of orkloop."""
    return name.split(".")[0] in ("ork", "orkloop")


def finish(code):
    """What an interpreter does at its end, as far as ork can tell: exit handlers, closed files, flushed streams."""
    import atexit
    import threading
    threading._shutdown()
    atexit._run_exitfuncs()
    for name in [n for n in sys.modules if n == "__main__" or of_ork(n)]:
        sys.modules[name].__dict__.clear()
    gc.collect()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except (OSError, ValueError) as e:
            os.write(2, f"Exception ignored while flushing {stream.name}: {type(e).__name__}: {e}\n".encode())
            code = FLUSH_FAILED
    return code


def call_child(request, ork, formats):
    """The child of the server, one call; its exit code."""
    fds = [os.open(os.devnull, os.O_RDONLY)] + [os.open(request[k], os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
                                                for k in ("out", "err")]
    for target, fd in enumerate(fds):
        os.dup2(fd, target)
    for fd in fds:
        if fd > 2:
            os.close(fd)
    os.environ.clear()
    os.environ.update(request["env"])
    time.tzset()
    os.chdir(request["cwd"])
    sys.meta_path.insert(0, KeptFinder(os.path.dirname(ork)))
    return run_child(ork, [ork if request["code"] is None else "-c", *request["argv"]], request["code"], formats)


def warm(ork):
    """Import ork once in the server and drop its modules again. What stays: the compiled patterns in the cache of re
    and the modules argparse loads for its first parser. Then freeze what the server holds, so that the collection at
    the end of a call looks only at what the call made."""
    finder, path = KeptFinder(os.path.dirname(ork)), sys.path[:]
    sys.meta_path.insert(0, finder)
    try:
        __import__("ork")
        sys.modules["argparse"].ArgumentParser(prog="ork").format_usage()
    except Exception:
        pass
    sys.meta_path.remove(finder)
    sys.path[:] = path
    for name in [n for n in sys.modules if of_ork(n)]:
        del sys.modules[name]
    gc.collect()
    gc.freeze()


def serve(ork):
    """The server until end of file on stdin. What a call asked for just before that is still started: its caller was
    told that it runs."""
    global ORK, launch
    ORK = ork
    launches, launch = os.pipe()
    try:
        serve_calls(ork, launches)
    finally:
        os.close(launch)
        while select.select([launches], [], [], LAST_LAUNCH_WAIT)[0] and start_launches(launches):
            pass


def serve_calls(ork, launches):
    """One JSON request per line on stdin, one {"rc": n} per line on stdout. A call's answer goes before the launches
    that wait, and these go before the next call."""
    for name in PRELOAD:
        __import__(name)
    sys.path[0] = os.path.dirname(ork)
    formats = [(n, (getattr(sys, n).encoding, getattr(sys, n).errors)) for n in ("stdin", "stdout", "stderr")]
    seen, buffer = {}, b""
    refresh(ork, seen)
    warm(ork)
    while True:
        while b"\n" not in buffer:
            ready = select.select([0, launches], [], [])[0]
            if launches in ready:
                start_launches(launches)
            if 0 not in ready:
                continue
            part = os.read(0, 65536)
            if not part:
                return
            buffer += part
        line, buffer = buffer.split(b"\n", 1)
        request = json.loads(line)
        refresh(ork, seen)
        sys.stdout.flush()
        sys.stderr.flush()
        pid = os.fork()
        if pid == 0:
            live(call_child, request, ork, formats)
        pidfd = os.pidfd_open(pid)
        while pidfd not in (ready := select.select([0, pidfd, launches], [], [])[0]):
            if launches in ready:
                start_launches(launches)
            if 0 not in ready:
                continue
            part = os.read(0, 65536)
            if not part:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)
                return
            buffer += part
        os.close(pidfd)
        rc = os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])
        answer = memoryview(json.dumps({"rc": rc}).encode() + b"\n")
        while answer:
            answer = answer[os.write(1, answer):]


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] != "--serve":
        sys.exit("usage: orkfork.py --serve ORK")
    serve(sys.argv[2])
else:
    import atexit
    CLIENT = Client()
    run = CLIENT.run
    atexit.register(CLIENT.stop)
    if hasattr(os, "register_at_fork"):
        os.register_at_fork(after_in_child=CLIENT.forget)
