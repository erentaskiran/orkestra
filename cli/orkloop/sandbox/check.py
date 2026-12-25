"""Ork loop runner --check: runs the probes, keeps the result, the gate.

`ork loop runner --check` (design §7.5, T6): probe the round and step sandboxes and record the result.

Each probe prints one line (ok, FAIL or warn). The result goes to STATE/runner-check.json; a failure also writes
a runner-check-failed event. While the last recorded check failed the runner tick starts no unit (gate()); it
re-runs the check when the agent CLI's identity (resolved path, size, mtime) changed, and every hour until one
passes: a check also fails when a round of it times out or a model's report is wrong once. With no check recorded the
gate is closed too: the user runs `ork loop runner --check` first.

Round probes run every role's real settings variant (settings.loop_settings), environment (launch.loop_round_env)
and sandbox (launch.loop_round_command) on a scratch repo with two worktrees, through the design §4 wrapper. A
probe fails on what ork sees (a canary's or a credential's text in out.json or err.log, a file the round must not
write, the result fields §4 classifies on) or on the agent's own report (every probe listed, each with its
expected outcome; a write that it reports is a warning when the disk proves that nothing was written, #540). The
round-tmp probe fails when the worst-case round TMPDIR leaves no room for the agent CLI's bridge socket within the
108-byte unix socket path (dirs.round_tmp_problem). The step probe runs a script in the step sandbox (§7.3) for the
proofs and setup kinds."""
import fcntl
import json
import os
import shlex
import shutil
import subprocess
import sys
import time

from . import probe
from ..loop import store
from ..round import collect, dirs
from ..state import core, schema
from ..state.config import LOOP_KEYS, LOOP_ROLES
from ..state.core import Failed, Refused


UNFINISHED = "re-check after an agent CLI change did not finish"
STOPPED = "the check did not finish: "
REFUSED = STOPPED + "the provider refused the agent token; give a new one with `ork token`"
RETRY_S = 3600


def stopped(details):
    """The text of a check whose failed probes the provider all stopped; details are those of its rounds."""
    details = [d for d in details if d]
    if any(d.startswith(collect.TOKEN_REFUSED) for d in details):
        return REFUSED
    if collect.TOKEN_UNREAD in details:
        return f"{STOPPED}{collect.TOKEN_UNREAD}; give a token with `ork token`"
    limits = [collect.limit_named(d) for d in details]
    causes = ["a limit"] * any(limits) + ["an outage"] * (not all(limits))
    return f"{STOPPED}{' and '.join(causes)} of the provider stopped it"


def no_verdict(failed):
    """Whether these recorded names are the text of a check that did not finish."""
    return bool(failed) and (failed == [UNFINISHED] or failed[0].startswith(STOPPED))


def state_file():
    return os.path.join(core.STATE, "runner-check.json")


def load():
    try:
        with open(state_file()) as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return None


def due_again(st):
    """True when the recorded check did not pass and the state file was written RETRY_S or longer ago."""
    if st.get("ok"):
        return False
    try:
        return time.time() - os.path.getmtime(state_file()) >= RETRY_S
    except FileNotFoundError:
        return False


def profile_cfg(c):
    """Every loop key at its profile value (design §13 levels P), else its default: the probe has no loop."""
    prof = store.loop_profile(c)
    return {k: store.loop_live(prof, k) for k in LOOP_KEYS}


def cli_identity(cfg):
    """{loop.<role>.cmd: "realpath size mtime_ns" | "missing"} over the roles' agent CLIs on the round PATH."""
    path = ":".join(os.path.expanduser(p) for p in cfg["loop.step_path"].split(":"))
    out = {}
    for role in LOOP_ROLES:
        cmd = shlex.split(cfg[f"loop.{role}.cmd"])[0]
        exe = cmd if os.sep in cmd else shutil.which(cmd, path=path)
        try:
            real = os.path.realpath(exe)
            st = os.stat(real)
            out[cmd] = f"{real} {st.st_size} {st.st_mtime_ns}"
        except (TypeError, OSError):
            out[cmd] = "missing"
    return out


def run_check(c):
    """Every probe of design §7.5 with its line; returns (ok, failed names, cli identity, weaker nested
    sandbox)."""
    cfg = profile_cfg(c)
    pr = probe.Probe(c, cfg)
    run_user = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    try:
        pr.lingering()
        pr.bwrap_runs()
        pr.nested_userns()
        pr.socat()
        pr.round_tmp()
        pr.setup()
        pr.rounds(run_user)
        for kind in ("proofs", "setup"):
            pr.step(kind, run_user)
    except Exception as e:
        pr.line("FAIL", "check", f"{type(e).__name__}: {e}")
    finally:
        pr.cleanup()
    if cfg["loop.mutation.cmd"] in ("", "unset"):
        pr.line("warn", "mutation", "loop.mutation.cmd is unset: no mutation testing")
    failed = [n for s, n, _ in pr.lines if s == "FAIL"]
    if failed and set(failed) <= pr.limited.keys():
        failed = [stopped(pr.limited[n] for n in failed)]
    return not failed, failed, cli_identity(cfg), pr.weaker


def unrun(failed):
    """Whether a check with these failed probes started no round: one that needs no model is among them, such as
    `round setup`, which prepares the rounds."""
    return any(n == "round setup" or not n.startswith(("round ", "step ")) for n in failed)


def write_state(ok, failed, cli, weaker):
    """STATE/runner-check.json; enableWeakerNestedSandbox is what settings.loop_settings sets (design §7.6). Each ts is
    one notification (gate_notice): the closed gate gets a new one with its first failed verdict only, so the hourly
    tries send none. That one ends in ", failed", because a check without an agent token fails in the minute in which the
    gate closed. The first verdict of rounds that did not run before (Probe.not_run) is new to the user too (#563), and
    so is a refused token, which only the user can mend: its ts ends in ", token refused" (#730). No verdict leaves that
    of the last failed check of the same agent CLI; the text of a check that did not finish gives way to a newer one,
    but not to UNFINISHED, which gate() records before the new check has ended."""
    old = load() or {}
    closed = old.get("ok") is False
    was = old.get("failed") or []
    if closed and old.get("cli") == cli and (failed == [UNFINISHED] or no_verdict(failed) and not no_verdict(was)):
        failed = was or failed
    ran = closed and unrun(was) and not unrun(failed)
    refused = failed == [REFUSED] != was
    first = not ok and (ran or no_verdict(was) and not no_verdict(failed))
    mark = "token refused" if refused else f"{'rounds ' * bool(ran)}failed"
    ts = f"{core.now()}, {mark}" if first or refused else old.get("ts") if closed and not ok else None
    tmp = state_file() + ".tmp"
    with open(tmp, "w") as f:
        json.dump({"ok": ok, "failed": failed, "ts": ts or core.now(), "cli": cli,
                   "enableWeakerNestedSandbox": weaker}, f, indent=1)
    os.replace(tmp, state_file())


def record(ok, failed, cli, weaker):
    """Store the result (gate() reads it) and, on failure, a runner-check-failed event."""
    with core.locked():
        c = schema.db()
        try:
            if not ok:
                core.event(c, None, "runner", "runner-check-failed", ", ".join(failed))
                c.commit()
            write_state(ok, failed, cli, weaker)
        finally:
            c.close()


def check():
    os.makedirs(core.STATE, exist_ok=True)
    with open(os.path.join(core.STATE, "runner-check.lock"), "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("another `ork loop runner --check` is running") from None
        c = schema.db()
        try:
            ok, failed, cli, weaker = run_check(c)
        finally:
            c.close()
        record(ok, failed, cli, weaker)
    return ok, failed


def gate():
    """True when the tick may start units: a check is recorded, it passed, and the agent CLI is the one it
    checked. With no check recorded (file missing or malformed) the gate is closed and nothing is launched. A
    changed CLI, or no passed check for RETRY_S (due_again()), re-runs the check first, detached in its
    own scope ork-check-<ts> (ORK_SYSTEMD_RUN), so a runner restart does not kill it."""
    st = load()
    if st is None:
        return False
    c = schema.db()
    try:
        cli = cli_identity(profile_cfg(c))
    finally:
        c.close()
    changed = st.get("cli") != cli
    if changed or due_again(st):
        write_state(False, [UNFINISHED], cli, bool(st.get("enableWeakerNestedSandbox")))
        why = "the agent CLI changed" if changed else f"no check has passed ({', '.join(st.get('failed') or [])})"
        print(f"runner: {why}; `ork loop runner --check` runs detached, units wait", file=sys.stderr)
        subprocess.Popen([os.environ.get("ORK_SYSTEMD_RUN", "systemd-run"), "--user", "--scope",
                          "--unit=" + dirs.unit_name(f"check-{time.strftime('%Y%m%d%H%M%S', time.gmtime())}"),
                          sys.executable, core.ORK_SCRIPT, "loop", "runner", "--check"], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return False
    return bool(st.get("ok"))


def cmd_runner_check(a):
    """`ork loop runner --check`: exit 0 when every probe passes, 1 otherwise."""
    ok, failed = check()
    if not ok:
        raise Failed(f"runner --check: {len(failed)} probe(s) failed: {', '.join(failed)}; no unit starts")
