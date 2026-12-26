"""Launches a step unit and finds the next due step.

ork loop: steps (design §3, §4, §7.2, §7.3, §14). A step is `ORK loop step L<id> <kind> --unit <seq>`, run
by the runner as a scope in orksteps.slice; every command it runs is its own scope in ork.slice, bound to the
step's scope, around the step sandbox. A step prints its verdict as one JSON object {event, detail} (D/out.json);
the runner collects it: `pass` releases the round the step follows, any other event goes to the phase table."""
import os
import shutil
import subprocess
import sys

from . import after, redphase, sync, trial as trial_mod
from ..loop import store, systemd
from ..round import collect, dirs, launch
from ..state import core
from ..sandbox.isolation import git_safe_args, step_bwrap_argv


STEP_SLICE = "orksteps.slice"
STEP_CUT = {"start": False, "commit": False, "collect": False, "setup": False, "redcheck": True, "verify": True,
            "proofs": True, "land": False, "trial": True, "sync": False, "briefcheck": True, "wrong": True,
            "loose": True}


def may_cut(kind, role):
    """Whether `ork loop pause --now` ends a loop's unit: every round, and the steps of STEP_CUT that neither push nor
    merge nor change the loop's worktree, branch or git state."""
    return kind == "round" or STEP_CUT.get(role, False)


def step_git(cwd, *args, check=True):
    """git with hooks and fsmonitor off (design §7.2). The caller checks the worktree pointer first. Output is
    decoded with errors="replace": a binary diff is scanned, never a crash, and ASCII bytes survive as they are."""
    p = subprocess.run(["git", *git_safe_args(), "-C", cwd, *args], capture_output=True, encoding="utf-8",
                       errors="replace")
    if check and p.returncode:
        raise core.Failed(f"git {' '.join(args)} failed ({p.returncode}) in {cwd}\n{core.tail(p.stdout + p.stderr)}")
    return p.stdout


def loop_common(c, loop):
    """The git common dir of the loop's repo, read from the job's repo (never through the loop worktree)."""
    repo = core.get_job(c, loop["job"])["repo"]
    return step_git(repo, "rev-parse", "--path-format=absolute", "--git-common-dir").strip()


def step_env(cfg, lid):
    """The step supervisor environment of design §4: the round list minus CLAUDE_* and ORK_ROUND*, TMPDIR and
    caches under STATE/tmp/L<id>, XDG_RUNTIME_DIR and DBUS_SESSION_BUS_ADDRESS for nested systemd-run, git's time
    limit for a silent server (core.end_silent_transfers), and the runner's own ORK_* overrides."""
    state = os.path.abspath(core.STATE)
    tmp = os.path.join(state, "tmp", dirs.owner(lid))
    env = {k: v for k, v in os.environ.items() if k.startswith("ORK_") and not k.startswith("ORK_ROUND")}
    env.update({"HOME": os.path.expanduser("~"),
                "PATH": ":".join(os.path.expanduser(p) for p in cfg["loop.step_path"].split(":")),
                "LANG": "C.UTF-8", "ORK_STATE": state, "TMPDIR": os.path.join(tmp, "tmp"),
                "PIP_CACHE_DIR": os.path.join(tmp, "pip"), "UV_CACHE_DIR": os.path.join(tmp, "uv"),
                "npm_config_cache": os.path.join(tmp, "npm")})
    for k in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "GIT_HTTP_LOW_SPEED_LIMIT", "GIT_HTTP_LOW_SPEED_TIME"):
        if k in os.environ:
            env[k] = os.environ[k]
    return env


def step_timeout(cfg):
    return int(float(cfg["loop.step_timeout_min"]) * 60)


def unit_launch(cfg, lid, seq, kind, record, owner=None):
    """Launch step unit u<seq> of loop L<lid> (L0 for a post step, None for a recheck, or owner for a trial
    of ork loose): make its D anew and its cache
    dirs, write the empty prompt.txt, call record(D, unit) to write the caller's rows and commit, then start the
    supervisor detached in orksteps.slice."""
    D = dirs.loop_unit_paths(lid, seq)[0]
    if owner:
        D = os.path.join(os.path.abspath(core.STATE), "loops", owner, f"u{seq}")
    owner = owner or dirs.owner(lid)
    unit, t = dirs.unit_name(f"{owner}-u{seq}"), step_timeout(cfg)
    env = step_env(cfg, lid)
    dirs.fresh_unit_dir(D)
    for k in ("TMPDIR", "PIP_CACHE_DIR", "UV_CACHE_DIR", "npm_config_cache"):
        os.makedirs(env[k], exist_ok=True)
    with open(os.path.join(D, "prompt.txt"), "w"):
        pass
    argv = [sys.executable, core.ORK_SCRIPT, "loop", "step", owner, kind, "--unit", str(seq)]
    srun = [os.environ.get("ORK_SYSTEMD_RUN", "systemd-run"), "--user", "--scope", f"--slice={STEP_SLICE}",
            f"--unit={unit}", "-p", f"RuntimeMaxSec={t + 60}", *systemd.memory_args(cfg),
            *launch.loop_wrapper(env, D, D, cfg["loop.timeout_bin"], t, argv)]
    record(D, unit)
    systemd.loop_spawn(srun, D)


def unit_outcome(D, rc, verdict):
    """(outcome, error) of a unit that wrote rc (design §15): 124 and 137 -> timeout; rc 0 -> ok, when verdict
    is set only with a string `event` in D/out.json (the error is then its detail unless the event is pass);
    anything else -> failed with the tail of D/err.log."""
    code = int(rc) if rc.lstrip("-").isdigit() else None
    if code in (124, 137):
        return systemd.memory_outcome(D, "timeout", f"timeout(1) exit {code}")
    if code == 0 and not verdict:
        return "ok", None
    result = collect.loop_json(store.loop_read(D, "out.json") or "") if code == 0 else None
    if result and isinstance(result.get("event"), str):
        return "ok", result.get("detail") if result["event"] != "pass" else None
    return systemd.memory_outcome(D, "failed", f"exit {rc}; {core.tail(store.loop_read(D, 'err.log') or '', 3)}")


def step_launch(c, loop, cfg, kind, retry):
    """Start step u<seq+1> (design §4): record the loop_units row (kind step, role = the step kind) and commit,
    then launch the supervisor detached in orksteps.slice."""
    lid, seq = loop["id"], (loop["seq"] or 0) + 1
    since = c.execute("SELECT heavy_since FROM loops WHERE id=?", (lid,)).fetchone()[0]

    def record(D, unit):
        c.execute("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, retry_of,"
                  " runner_build) VALUES(?,?,'step',?,?,?,?,?,?,?)",
                  (lid, seq, kind, loop["phase"], unit, D, store.loop_ts(store.loop_clock()), retry and retry["id"],
                   core.runner_build()))
        c.execute("UPDATE loops SET seq=?, heavy_since=NULL, updated=? WHERE id=?", (seq, core.now(), lid))
        if retry is not None:
            core.event(c, loop["job"], f"L{lid}", "unit-retry",
                       f"u{seq} retries u{retry['seq']} ({retry['outcome']})")
        waited = f", waited {max(0, store.loop_clock() - store.loop_epoch(since))} s" if since else ""
        core.event(c, loop["job"], f"L{lid}", "unit-start", f"u{seq} step {kind}{waited}")
        c.commit()
    unit_launch(cfg, lid, seq, kind, record)


def step_retry(loop, last):
    """True when last, the loop's last unit or None, is a step to run again: it was lost, timed out, failed or had no
    agent token (provider-limit) in the phase the loop is in now."""
    return (last is not None and last["kind"] == "step" and last["phase"] == loop["phase"]
            and last["outcome"] in ("lost", "timeout", "failed", "provider-limit"))


def step_due(c, loop):
    """(kind, retry unit or None) of the step loop L<id> needs next, or None: a retry of a lost, timed-out or
    failed step, only in the phase that step was started in (step_retry); the next step the last round waits for
    (launch.round_step) while nothing but passed steps came after it (a step that parked the loop is not re-run by
    a resume); setup before the red round (redphase.setup_due) and, with TDD off, before a green, review or acceptance
    round (redphase.rounds_setup_due), whose steps do not count as passed steps for the rounds before them; start while the loop is in phase start; verify while it
    is in phase verify with an attempt."""
    if loop["phase"] == "land" and loop["attempt"]: return trial_mod.land_due(c, loop)
    if loop["phase"] == "sync" and loop["attempt"]: return sync.sync_due(c, loop)
    last = c.execute("SELECT * FROM loop_units WHERE loop=? AND outcome IS NOT 'ended' ORDER BY seq DESC LIMIT 1",
                     (loop["id"],)).fetchone()
    if step_retry(loop, last) and not after.red_refused(last):
        return last["role"], last
    rnd = c.execute("SELECT * FROM loop_units WHERE loop=? AND kind='round' AND outcome IS NOT 'ended' ORDER BY seq"
                    " DESC LIMIT 1", (loop["id"],)).fetchone()
    marks = ",".join("?" * len(redphase.ROUND_SETUP_PHASES))
    before = c.execute(f"SELECT * FROM loop_units WHERE loop=? AND NOT (kind='step' AND role='setup' AND phase IN ({marks}))"
                       " AND outcome IS NOT 'ended' ORDER BY seq DESC LIMIT 1",
                       (loop["id"], *redphase.ROUND_SETUP_PHASES)).fetchone()
    held = rnd and (before["id"] == rnd["id"]
                    or (collect.loop_json(store.loop_read(before["dir"], "out.json") or "") or {}).get("event") == "pass")
    kind = held and launch.round_step(c, loop, rnd)
    if kind:
        return kind, None
    if redphase.setup_due(c, loop) or redphase.rounds_setup_due(c, loop):
        return "setup", None
    if loop["phase"] == "start":
        return "start", None
    return ("verify", None) if loop["phase"] == "verify" and loop["attempt"] else None


def step_command(ctx, k, kind, trial, command, junit_dir=None):
    """Run one step command (design §4, §7.3) and return its exit code (None without rc): a scope in ork.slice
    bound to the step's scope, the wrapper writing D/c<k>/{out.json, err.log, peak, rc}, the step sandbox.
    A command that failed after the kernel killed one of its processes for memory fails the step and is no verdict
    on the code (#455); a mutation run is judged by its score, because a mutant may eat all memory."""
    cfg, u = ctx["cfg"], ctx["unit"]
    Dk = os.path.join(u["dir"], f"c{k}")
    shutil.rmtree(Dk, ignore_errors=True)
    os.makedirs(Dk)
    with open(os.path.join(Dk, "prompt.txt"), "w"):
        pass
    if junit_dir:
        os.makedirs(junit_dir, exist_ok=True)
    t = step_timeout(cfg)
    bw = step_bwrap_argv(kind, trial, home=os.path.expanduser("~"), git_common=ctx["common"],
                         ro_paths=[p.strip() for p in cfg["loop.step_ro_paths"].split(",") if p.strip()],
                         path=cfg["loop.step_path"], pkg=ctx["pkg"], junit_dir=junit_dir,
                         trial2=trial if kind == "mutation" else None, masks=dirs.sandbox_masks(),
                         bwrap=os.environ.get("ORK_BWRAP", "bwrap"))
    srun = [os.environ.get("ORK_SYSTEMD_RUN", "systemd-run"), "--user", "--scope",
            f"--slice={cfg['admission.slice']}", f"--unit={u['unit']}-c{k}", "-p", f"BindsTo={u['unit']}.scope",
            "-p", f"RuntimeMaxSec={t + 60}", *systemd.memory_args(cfg), *ctx.get("props", ()),
            *launch.loop_wrapper(step_env(cfg, ctx["loop"]["id"]), Dk, trial, cfg["loop.timeout_bin"], t,
                                bw + [command])]
    subprocess.run(srun, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rc = (store.loop_read(Dk, "rc") or "").strip()
    if not rc:
        systemd.memory_gone(f"{u['unit']}-c{k}", Dk)
    killed = systemd.memory_kill(Dk)
    if killed and rc != "0" and kind != "mutation":
        raise core.Failed(f"{kind} command c{k} exit {rc or '-'}: {killed}")
    return int(rc) if rc.lstrip("-").isdigit() else None
