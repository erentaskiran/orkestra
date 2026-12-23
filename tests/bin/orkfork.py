"""Run ork.py in a child forked from a prepared process, for the test helpers (#332).

run(argv, env, timeout) answers like subprocess.run([sys.executable, ORK, *argv], env=env, capture_output=True,
text=True, timeout=timeout). The first call starts `orkfork.py --serve ORK`, one server per test process, which has
ork's standard library modules loaded and its code compiled; each call is a child forked from it that runs ork.py as
__main__ from the start. With code=TEXT the child runs that Python text instead, like `python3 -I -c TEXT ARGV`; the
text can import ork. ORK_TEST_SPAWN=1, a call with other start-up variables than the server's, and a system without
pidfd use a cold start. The server ends at end of file on its stdin, that is when the test process dies, and takes a
running call with it."""
import gc
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
from _frozen_importlib_external import SourceFileLoader, spec_from_file_location

ORK = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "scripts", "ork.py")
PRELOAD = ("argparse", "ast", "base64", "calendar", "contextlib", "datetime", "errno", "fcntl", "fnmatch", "glob",
           "hashlib", "hmac", "http.client", "io", "posixpath", "pwd", "random", "re", "secrets", "shlex", "socket",
           "sqlite3", "ssl", "stat", "string", "unicodedata", "urllib.error", "urllib.parse", "urllib.request", "uuid",
           "xml.etree.ElementTree", "zoneinfo")
SETUP_FAILED = 70
FLUSH_FAILED = 120
STOP_WAIT = 5


def startup_vars(env):
    """The variables that act only when an interpreter starts."""
    return {k: v for k, v in env.items() if k in ("LANG", "LANGUAGE") or k.startswith(("LC_", "PYTHON"))}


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
    """Finds ork, orkloop and its modules, for the files whose code is kept."""

    def __init__(self, scripts):
        self.ork, self.package = os.path.join(scripts, "ork.py"), os.path.join(scripts, "orkloop")

    def find_spec(self, name, path=None, target=None):
        if name == "ork":
            file, where = self.ork, None
        elif name == "orkloop":
            file, where = os.path.join(self.package, "__init__.py"), [self.package]
        elif name.startswith("orkloop.") and name.count(".") == 1:
            file, where = os.path.join(self.package, name[8:] + ".py"), None
        else:
            return None
        if file not in KeptLoader.kept:
            return None
        return spec_from_file_location(name, file, loader=KeptLoader(name, file), submodule_search_locations=where)


def refresh(ork, seen):
    """Load the code of ork.py and orkloop/*.py: from __pycache__ when a file is new here, compiled when it changed or
    was broken. Drop what is gone, unreadable or broken."""
    package = os.path.join(os.path.dirname(ork), "orkloop")
    try:
        files = [ork] + [os.path.join(package, n) for n in sorted(os.listdir(package)) if n.endswith(".py")]
    except OSError:
        files = [ork]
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


def run_main(ork, text=None):
    """Run ork.py, or text, as __main__; (exit code, whether to leave by SIGINT)."""
    main = types.ModuleType("__main__")
    main.__builtins__ = __builtins__
    if text is None:
        main.__file__ = ork
    sys.modules["__main__"] = main
    try:
        code = KeptLoader.kept.get(ork) if text is None else compile(text, "<string>", "exec", dont_inherit=True)
        if code is None:
            with open(ork, "rb") as f:
                code = compile(f.read(), ork, "exec", dont_inherit=True)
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
    """The forked child. It never returns."""
    code = SETUP_FAILED
    try:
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
        for fd, (name, (encoding, errors)) in enumerate(formats):
            stream = open(fd, "w" if fd else "r", encoding=encoding, errors=errors, closefd=False,
                          buffering=1 if fd == 2 else -1)
            setattr(sys, name, stream)
            setattr(sys, f"__{name}__", stream)
        sys.argv = [ork if request["code"] is None else "-c", *request["argv"]]
        sys.meta_path.insert(0, KeptFinder(os.path.dirname(ork)))
        code, interrupted = run_main(ork, request["code"])
        code = finish(code)
        if interrupted:
            signal.signal(signal.SIGINT, signal.SIG_DFL)
            os.kill(os.getpid(), signal.SIGINT)
    except BaseException as e:
        os.write(2, f"orkfork: {type(e).__name__}: {e}\n".encode())
    finally:
        os._exit(code & 0xFF)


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
    """The server: one JSON request per line on stdin, one {"rc": n} per line on stdout, until end of file."""
    for name in PRELOAD:
        __import__(name)
    sys.path[0] = os.path.dirname(ork)
    formats = [(n, (getattr(sys, n).encoding, getattr(sys, n).errors)) for n in ("stdin", "stdout", "stderr")]
    seen, buffer = {}, b""
    refresh(ork, seen)
    warm(ork)
    while True:
        while b"\n" not in buffer:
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
            call_child(request, ork, formats)
        pidfd = os.pidfd_open(pid)
        while pidfd not in select.select([0, pidfd], [], [])[0]:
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
