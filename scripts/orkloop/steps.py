"""ork loop: steps (design §3, §4, §7.2, §7.3, §14). A step is `ORK loop step L<id> <kind> --unit <seq>`, run
by the runner as a scope in orksteps.slice; every command it runs is its own scope in ork.slice, bound to the
step's scope, around the step sandbox. A step prints its verdict as one JSON object {event, detail} (D/out.json);
the runner collects it: `pass` releases the round the step follows, any other event goes to the phase table."""
import argparse
import contextlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys

from . import core, tdd, units
from .admission import step_peak
from .core import Refused, Usage
from .guards import parse_junit, secret_hits
from .isolation import git_config_hash, git_safe_args, step_bwrap_argv, worktree_pointer_ok
from .phase import loop_transition

STEP_SLICE = "orksteps.slice"
STEP_PARKS = ("git-tamper", "secret-in-diff", "readonly-violation", "worktree-missing")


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
    caches under STATE/tmp/L<id>, XDG_RUNTIME_DIR and DBUS_SESSION_BUS_ADDRESS for nested systemd-run, and the
    runner's own ORK_* overrides."""
    state = os.path.abspath(core.STATE)
    tmp = os.path.join(state, "tmp", f"L{lid}")
    env = {k: v for k, v in os.environ.items() if k.startswith("ORK_") and not k.startswith("ORK_ROUND")}
    env.update({"HOME": os.path.expanduser("~"),
                "PATH": ":".join(os.path.expanduser(p) for p in cfg["loop.step_path"].split(":")),
                "LANG": "C.UTF-8", "ORK_STATE": state, "TMPDIR": os.path.join(tmp, "tmp"),
                "PIP_CACHE_DIR": os.path.join(tmp, "pip"), "UV_CACHE_DIR": os.path.join(tmp, "uv"),
                "npm_config_cache": os.path.join(tmp, "npm")})
    for k in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS"):
        if k in os.environ:
            env[k] = os.environ[k]
    return env


def step_timeout(cfg):
    return int(float(cfg["loop.step_timeout_min"]) * 60)


def unit_launch(cfg, lid, seq, kind, record):
    """Launch step unit u<seq> of loop L<lid> (L0 for a post step): make its D and cache dirs, write the empty
    prompt.txt, call record(D, unit) to write the caller's rows and commit, then start the supervisor detached
    in orksteps.slice."""
    D = units.loop_unit_paths(lid, seq)[0]
    unit, t = units.unit_name(f"L{lid}-u{seq}"), step_timeout(cfg)
    env = step_env(cfg, lid)
    for p in (D, *(env[k] for k in ("TMPDIR", "PIP_CACHE_DIR", "UV_CACHE_DIR", "npm_config_cache"))):
        os.makedirs(p, exist_ok=True)
    with open(os.path.join(D, "prompt.txt"), "w"):
        pass
    argv = [sys.executable, core.ORK_SCRIPT, "loop", "step", f"L{lid}", kind, "--unit", str(seq)]
    srun = [os.environ.get("ORK_SYSTEMD_RUN", "systemd-run"), "--user", "--scope", f"--slice={STEP_SLICE}",
            f"--unit={unit}", "-p", f"RuntimeMaxSec={t + 60}",
            *units.loop_wrapper(env, D, D, cfg["loop.timeout_bin"], t, argv)]
    record(D, unit)
    units.loop_spawn(srun, D)


def unit_outcome(D, rc, verdict):
    """(outcome, error) of a unit that wrote rc (design §15): 124 and 137 -> timeout; rc 0 -> ok, when verdict
    is set only with a string `event` in D/out.json (the error is then its detail unless the event is pass);
    anything else -> failed with the tail of D/err.log."""
    code = int(rc) if rc.lstrip("-").isdigit() else None
    if code in (124, 137):
        return "timeout", f"timeout(1) exit {code}"
    if code == 0 and not verdict:
        return "ok", None
    result = units.loop_json(units.loop_read(D, "out.json") or "") if code == 0 else None
    if result and isinstance(result.get("event"), str):
        return "ok", result.get("detail") if result["event"] != "pass" else None
    return "failed", f"exit {rc}; {core.tail(units.loop_read(D, 'err.log') or '', 3)}"


def step_launch(c, loop, cfg, kind, retry):
    """Start step u<seq+1> (design §4): record the loop_units row (kind step, role = the step kind) and commit,
    then launch the supervisor detached in orksteps.slice."""
    lid, seq = loop["id"], (loop["seq"] or 0) + 1
    since = c.execute("SELECT heavy_since FROM loops WHERE id=?", (lid,)).fetchone()[0]

    def record(D, unit):
        c.execute("INSERT INTO loop_units(loop, seq, kind, role, phase, unit, dir, started, retry_of,"
                  " runner_build) VALUES(?,?,'step',?,?,?,?,?,?,?)",
                  (lid, seq, kind, loop["phase"], unit, D, units.loop_ts(units.loop_clock()), retry and retry["id"],
                   core.runner_build()))
        c.execute("UPDATE loops SET seq=?, heavy_since=NULL, updated=? WHERE id=?", (seq, core.now(), lid))
        if retry is not None:
            core.event(c, loop["job"], f"L{lid}", "unit-retry",
                       f"u{seq} retries u{retry['seq']} ({retry['outcome']})")
        waited = f", waited {max(0, units.loop_clock() - units.loop_epoch(since))} s" if since else ""
        core.event(c, loop["job"], f"L{lid}", "unit-start", f"u{seq} step {kind}{waited}")
        c.commit()
    unit_launch(cfg, lid, seq, kind, record)


def step_retry(loop, last):
    """True when last, the loop's last unit or None, is a step to run again: it was lost, timed out or failed in
    the phase the loop is in now."""
    return (last is not None and last["kind"] == "step" and last["outcome"] in ("lost", "timeout", "failed")
            and last["phase"] == loop["phase"])


def step_due(c, loop):
    """(kind, retry unit or None) of the step loop L<id> needs next, or None: a retry of a lost, timed-out or
    failed step, only in the phase that step was started in (step_retry); the next step the last round waits for
    (units.round_step) while nothing but passed steps came after it (a step that parked the loop is not re-run by
    a resume); setup before the red round (tdd.setup_due); start while the loop is in phase start; verify while it
    is in phase verify with an attempt."""
    if loop["phase"] == "land" and loop["attempt"]: return sys.modules[__package__ + ".landing"].land_due(c, loop)
    if loop["phase"] == "sync" and loop["attempt"]: return sys.modules[__package__ + ".landing"].sync_due(c, loop)
    last = c.execute("SELECT * FROM loop_units WHERE loop=? ORDER BY seq DESC LIMIT 1", (loop["id"],)).fetchone()
    if step_retry(loop, last) and not red_refused(last):
        return last["role"], last
    rnd = c.execute("SELECT * FROM loop_units WHERE loop=? AND kind='round' ORDER BY seq DESC LIMIT 1",
                    (loop["id"],)).fetchone()
    held = rnd and (last["id"] == rnd["id"]
                    or (units.loop_json(units.loop_read(last["dir"], "out.json") or "") or {}).get("event") == "pass")
    kind = held and units.round_step(c, loop, rnd)
    if kind:
        return kind, None
    if tdd.setup_due(c, loop):
        return "setup", None
    if loop["phase"] == "start":
        return "start", None
    return ("verify", None) if loop["phase"] == "verify" and loop["attempt"] else None


def step_command(ctx, k, kind, trial, command, junit_dir=None):
    """Run one step command (design §4, §7.3) and return its exit code (None without rc): a scope in ork.slice
    bound to the step's scope, the wrapper writing D/c<k>/{out.json, err.log, peak, rc}, the step sandbox."""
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
                         trial2=trial if kind == "mutation" else None, masks=units.sandbox_masks(),
                         bwrap=os.environ.get("ORK_BWRAP", "bwrap"))
    srun = [os.environ.get("ORK_SYSTEMD_RUN", "systemd-run"), "--user", "--scope",
            f"--slice={cfg['admission.slice']}", f"--unit={u['unit']}-c{k}", "-p", f"BindsTo={u['unit']}.scope",
            "-p", f"RuntimeMaxSec={t + 60}",
            *units.loop_wrapper(step_env(cfg, ctx["loop"]["id"]), Dk, trial, cfg["loop.timeout_bin"], t,
                                bw + [command])]
    subprocess.run(srun, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    rc = (units.loop_read(Dk, "rc") or "").strip()
    return int(rc) if rc.lstrip("-").isdigit() else None


def held_round(c, u):
    """The round a commit or collect step follows: the last round before it."""
    r = c.execute("SELECT * FROM loop_units WHERE loop=? AND kind='round' AND seq<? ORDER BY seq DESC LIMIT 1",
                  (u["loop"], u["seq"])).fetchone()
    if r is None:
        raise Usage(f"L{u['loop']} u{u['seq']}: no round before this step")
    return r


def git_tamper(ctx, rnd):
    """Design §7.2, S4: the loop worktree's .git must point into the repo's common dir (checked before any git
    call on it), and the hooks and code-executing config must hash as they did when round rnd started. A worktree
    directory that no longer exists is not tampering: it returns worktree-missing."""
    wt, common = ctx["wt"], ctx["common"]
    if not wt or not os.path.isdir(wt):
        return {"event": "worktree-missing", "detail": f"the attempt worktree {wt} is gone (removed by ork clean, "
                                                       f"cleanup or reconcile, or by hand)"}
    if not worktree_pointer_ok(wt, common):
        return {"event": "git-tamper", "detail": f"{wt}/.git does not point to {common}/worktrees/<name>"}
    want = (units.loop_read(rnd["dir"], "githash") or "").strip()
    if not want:
        return {"event": "git-tamper", "detail": f"no git hash was taken when u{rnd['seq']} started"}
    if git_config_hash(common) != want:
        return {"event": "git-tamper", "detail": f"git hooks or core/include/filter/diff/merge config changed "
                                                 f"during u{rnd['seq']}"}
    return None


@contextlib.contextmanager
def trial_worktree(repo, lid, sha, name=""):
    """A fresh trial worktree STATE/trial/L<id><name> at sha (B4, design §4: one per loop and name, so a re-run
    after a kill drops the last; verify's hidden and mutation runs take their own names), removed when the block
    ends."""
    path = os.path.join(os.path.abspath(core.STATE), "trial", f"L{lid}{name}")

    def drop():
        with core.locked(repo):
            if os.path.exists(path):
                step_git(repo, "worktree", "remove", "--force", path, check=False)
                shutil.rmtree(path, ignore_errors=True)
            step_git(repo, "worktree", "prune", check=False)

    drop()
    with core.locked(repo):
        step_git(repo, "worktree", "add", "-q", "--detach", path, sha)
    try:
        for p in (".ork-tmp", ".pytest_cache"):
            os.makedirs(os.path.join(path, p), exist_ok=True)
        yield path
    finally:
        drop()


def step_start(c, ctx):
    """Design §14: attempt-new (marker collapsed='loop'), which records the attempt in loops.attempt in the
    commit that makes it, so the loop's own attempt is reused by a re-run after a kill and no other loop's is
    ever taken; then the baseline (T1): loop.suite_junit_cmd in the step sandbox on a trial worktree at the
    attempt's base, after the loop's SETUP when it has one (a SETUP failure fails the step). The baseline's failing
    list holds every test that did not pass on the base, skipped included. No baseline with
    loop.tdd auto turns TDD off, with one tdd-off event (_tdd_off)."""
    loop, u = ctx["loop"], ctx["unit"]
    lid, aid = loop["id"], loop["attempt"]
    if aid and core.get_attempt(c, aid)["state"] == "planned":
        aid = None
    if not aid:
        out = io.StringIO()
        try:
            with contextlib.redirect_stdout(out):
                core.attempt_new(argparse.Namespace(job=loop["job"], n=loop["n"], collapse="loop", loop=lid))
        except Refused as e:
            return {"event": "start-refused", "detail": str(e)}
        aid = json.loads(out.getvalue())["attempt"]
    at = core.get_attempt(c, aid)
    cmd = ctx["cfg"]["loop.suite_junit_cmd"]
    if cmd in ("", "unset"):
        _tdd_off(c, loop, ctx["cfg"], "loop.suite_junit_cmd is unset")
        return {"event": "started", "detail": f"attempt {aid}; loop.suite_junit_cmd unset: no baseline, TDD auto off"}
    have = c.execute("SELECT count FROM baseline WHERE loop=?", (lid,)).fetchone()
    if have:
        return {"event": "started", "detail": f"attempt {aid}; baseline already recorded ({have['count']} tests)"}
    repo = core.get_job(c, loop["job"])["repo"]
    junit_dir = os.path.join(u["dir"], "junit")
    junit = os.path.join(junit_dir, "baseline.xml")
    with trial_worktree(repo, lid, at["base_sha"]) as trial:
        if os.path.exists(junit):
            os.remove(junit)
        err = tdd.setup_trial(c, ctx, trial)
        if not err:
            rc = tdd.step_cmd(ctx, "suite", trial, cmd.replace("{junit}", shlex.quote(junit)), junit_dir)[1]
    if err:
        raise core.Failed(f"{err} before the baseline; see {u['dir']}/c{ctx['k']}")
    try:
        with open(junit) as f:
            ids = parse_junit(f.read())
    except (OSError, ValueError, SyntaxError) as e:
        _tdd_off(c, loop, ctx["cfg"], f"loop.suite_junit_cmd gave no JUnit report on the base (exit {rc})")
        return {"event": "started", "detail": f"attempt {aid}; loop.suite_junit_cmd gave no JUnit report on the "
                                              f"base (exit {rc}; {type(e).__name__}): TDD auto off"}
    failing = sorted(t for t, o in ids.items() if o != "passed")
    with core.locked():
        c.execute("INSERT OR REPLACE INTO baseline(loop, base, test_ids, failing, count) VALUES(?,?,?,?,?)",
                  (lid, at["base_sha"], json.dumps(sorted(ids)), json.dumps(failing), len(ids)))
        c.commit()
    return {"event": "started", "detail": f"attempt {aid}; baseline {len(ids)} tests, {len(failing)} not passed"}


def _tdd_off(c, loop, cfg, why):
    """T1: with loop.tdd auto and no baseline TDD is off; one tdd-off event per loop says so and why."""
    if cfg["loop.tdd"] != "auto" or c.execute("SELECT 1 FROM events WHERE ref=? AND kind='tdd-off'",
                                              (f"L{loop['id']}",)).fetchone():
        return
    with core.locked():
        core.event(c, loop["job"], f"L{loop['id']}", "tdd-off", f"loop.tdd auto is off: {why} (T1); no red round, "
                                                                "no hidden tests, no canaries")
        c.commit()


def commit_text(c, loop, tail):
    """A loop commit message: the task's title on one line, an empty line and tail; only tail without a title."""
    row = c.execute("SELECT title FROM tasks WHERE job=? AND n=?", (loop["job"], loop["n"])).fetchone()
    title = " ".join((row[0] or "").split()) if row else ""
    return f"{title}\n\n{tail}" if title else tail


def step_commit(c, ctx):
    """L8, design §7.2: after red and green, commit the loop worktree as ork (hooks off) with the repo's author,
    the task's title as subject and `L<id> u<seq> <role>` in the body (commit_text), record the sha in loop_commits
    and, for green, a dispatches row (role implement). The staged diff is scanned first for the agent token's value
    and secret patterns: a hit commits nothing. After red only its test and contract deps files are staged
    (tdd.red_stage) and the cleanup and marker scan follow (tdd.red_finish, design §6)."""
    loop, u = ctx["loop"], ctx["unit"]
    rnd = held_round(c, u)
    bad = git_tamper(ctx, rnd)
    if bad:
        return bad
    wt, lid = ctx["wt"], loop["id"]
    tail = f"L{lid} u{rnd['seq']} {rnd['role']}"
    msg = commit_text(c, loop, tail)
    mark = os.path.join(rnd["dir"], "commit.json")
    repo = core.get_job(c, loop["job"])["repo"]
    red = rnd["role"] == "red"
    with core.locked(repo):
        head = step_git(wt, "rev-parse", "HEAD").strip()
        parent = json.loads(units.loop_read(rnd["dir"], "commit.json") or "{}").get("parent")
        if (parent and head != parent and step_git(wt, "rev-parse", "HEAD^", check=False).strip() == parent
                and step_git(wt, "log", "-1", "--format=%B", "HEAD").strip().splitlines()[-1:] == [tail]):
            sha = head
        else:
            if red:
                stage = tdd.red_stage(c, ctx, rnd)
                if stage:
                    step_git(wt, "--literal-pathspecs", "add", "-A", "--", *stage)
            else:
                step_git(wt, "add", "-A")
            diff = step_git(wt, "diff", "--cached", "--no-color", "--text")
            hits = secret_hits(diff, [units.loop_auth_token(ctx["cfg"])])
            if hits:
                step_git(wt, "reset", "-q")
                return {"event": "secret-in-diff", "detail": "; ".join(hits)}
            merging = step_git(wt, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).strip()
            if not diff.strip() and not merging:
                sha = None
            else:
                with open(mark, "w") as f:
                    json.dump({"parent": head}, f)
                step_git(wt, "commit", "-q", "--no-verify", "--cleanup=whitespace", "-m", msg)
                sha = step_git(wt, "rev-parse", "HEAD").strip()
    if red:
        tdd.red_finish(c, ctx, rnd, sha or head)
    if sha is None:
        return {"event": "pass", "detail": "nothing to commit"}
    with core.locked():
        c.execute("INSERT OR IGNORE INTO loop_commits(loop, unit, sha, role) VALUES(?,?,?,?)",
                  (lid, rnd["id"], sha, rnd["role"]))
        if rnd["role"] == "green" and not c.execute("SELECT 1 FROM dispatches WHERE attempt=? AND role='implement'"
                                                    " AND head=?", (loop["attempt"], sha)).fetchone():
            c.execute("INSERT INTO dispatches(attempt, role, round, head, hash, path, ts) VALUES(?,?,?,?,?,?,?)",
                      (loop["attempt"], "implement", None, sha, None, rnd["dir"], core.now()))
        core.event(c, loop["job"], f"L{lid}", "committed", f"u{rnd['seq']} {rnd['role']} {sha}")
        c.commit()
    return {"event": "pass", "detail": f"committed {sha}"}


def step_collect(c, ctx):
    """After a read-only round: S4 git checks, then R7 (`git status --porcelain` must be empty), then, once red
    built the marker set, the marker scan of the worktree before green can see it (T7b, T11)."""
    rnd = held_round(c, ctx["unit"])
    bad = git_tamper(ctx, rnd)
    if bad:
        return bad
    dirty = step_git(ctx["wt"], "status", "--porcelain")
    if dirty.strip():
        return {"event": "readonly-violation", "detail": f"u{rnd['seq']} {rnd['role']} changed the worktree:\n"
                                                         + core.tail(dirty, 10)}
    hits = tdd.scan_tree(ctx["wt"], tdd.loop_markers(ctx["loop"]["id"]))
    if hits:
        return {"event": "readonly-violation", "detail": f"u{rnd['seq']} {rnd['role']} left hidden-test markers in "
                                                         f"{len(hits)} worktree file(s): " + ", ".join(hits[:10])}
    return {"event": "pass", "detail": "worktree unchanged"}


STEP_KINDS = {"start": step_start, "commit": step_commit, "collect": step_collect}


def cmd_loop_step(a):
    m = re.fullmatch(r"L?([0-9]+)", a.loop)
    if not m:
        raise Usage(f"expected a loop id like L3, got {a.loop!r}")
    lid = int(m.group(1))
    c = core.db()
    u = c.execute("SELECT * FROM loop_units WHERE loop=? AND seq=? AND kind='step'", (lid, a.unit)).fetchone()
    if u is None or u["role"] != a.kind:
        raise Usage(f"L{lid} has no {a.kind} step u{a.unit}")
    loop = units.loop_pin(c, c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone())
    ctx = {"loop": loop, "unit": u, "cfg": units.loop_cfg(c, loop), "common": loop_common(c, loop),
           "pkg": os.path.join(os.path.abspath(core.STATE), "pkgcache",
                               os.path.basename(core.get_job(c, loop["job"])["repo"]))}
    if a.kind != "start":
        if not loop["attempt"]:
            raise Usage(f"L{lid} has no attempt: the {a.kind} step needs the loop worktree")
        ctx["wt"] = core.get_attempt(c, loop["attempt"])["wt"]
    print(json.dumps(STEP_KINDS[a.kind](c, ctx)))


def red_refused(u):
    """A redcheck step that refused red's result (REFUSED, exit 3: T3, T4, T10). Re-running the step would refuse
    the same result, so it is not retried: step_after makes the red round invalid and red runs again."""
    return (u["kind"] == "step" and u["role"] == "redcheck" and u["outcome"] == "failed"
            and (units.loop_read(u["dir"], "rc") or "").strip() == "3")


def step_after(c, lid, u, outcome, result):
    """Advance the loop with a collected step: `pass` releases the round it follows (units.loop_after);
    start's events and the parking verdicts go to the phase table; lost, timeout and failed are retried once,
    except a redcheck refusal (red_refused): the red round it checked becomes invalid with the refusal as its
    error, so red is retried once with the gap in its prompt (L4) and a second refusal parks invalid-twice."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    if loop["state"] != "running":
        return
    detail = None
    if red_refused(u):
        rnd = held_round(c, u)
        refusal = core.tail(units.loop_read(u["dir"], "err.log") or "", 3)
        err = (f"the redcheck step u{u['seq']} refused this result: {refusal}\nReturn every test in tests[], those "
               "already committed included: the redcheck reads only the latest red result.")
        c.execute("UPDATE loop_units SET outcome='invalid', error=? WHERE id=?", (err, rnd["id"]))
        core.event(c, loop["job"], f"L{lid}", "invalid-result", f"u{rnd['seq']} red invalid: {core.tail(err, 3)}")
        units.loop_after(c, lid, c.execute("SELECT * FROM loop_units WHERE id=?", (rnd["id"],)).fetchone(),
                         "invalid", None)
        return
    if outcome != "ok":
        chain, uid = [], u["id"]
        while uid:
            r = c.execute("SELECT outcome, retry_of FROM loop_units WHERE id=?", (uid,)).fetchone()
            chain.append(r["outcome"])
            uid = r["retry_of"]
        if chain.count(outcome) < 2:
            return
        ev = f"{outcome}-twice"
        detail = f"u{u['seq']} {u['role']}: {core.tail(u['error'] or '', 3)}"
    else:
        ev = result["event"]
        if ev == "pass":
            rnd = held_round(c, u)
            if u["role"] not in units.round_steps(loop, rnd):
                return
            out = units.loop_json(units.loop_read(rnd["dir"], "out.json") or "") or {}
            units.loop_after(c, lid, rnd, rnd["outcome"], out.get("structured_output"))
            return
        if ev in STEP_PARKS:
            core.event(c, loop["job"], f"L{lid}", ev, f"u{u['seq']} {u['role']}: {result.get('detail') or ''}")
        if ev == "land-ci-missing":
            detail = result.get("detail")
    cfg = units.loop_cfg(c, loop)
    units.loop_apply(c, loop, loop_transition(units.loop_state(c, loop, cfg), ev, cfg), detail)


def step_collect_unit(c, lid, u, prof):
    """Collect one step unit (design §15): no rc -> units.loop_unit_gone; rc 0 and a verdict in out.json -> ok;
    124/137 -> timeout; anything else -> failed. The recorded peak is max(D/peak, D/c<k>/peak) (design §7.4)."""
    D, rc, result = u["dir"], (units.loop_read(u["dir"], "rc") or "").strip(), None
    if not rc:
        gone = units.loop_unit_gone(u, prof)
        if gone is None:
            return
        outcome, err = gone
        for k in range(1, 100):
            if not os.path.isdir(os.path.join(D, f"c{k}")):
                break
            units.loop_systemctl("stop", f"{u['unit']}-c{k}.scope")
    else:
        result = units.loop_json(units.loop_read(D, "out.json") or "")
        outcome, err = unit_outcome(D, rc, True)
    peak = step_peak(D)
    c.execute("UPDATE loop_units SET outcome=?, ended=?, peak_bytes=?, error=? WHERE id=?",
              (outcome, units.loop_ts(units.loop_clock()), peak or None, err or None, u["id"]))
    job = c.execute("SELECT job FROM loops WHERE id=?", (lid,)).fetchone()["job"]
    kind = {"lost": "unit-lost", "timeout": "timeout"}.get(outcome, "unit-end")
    verdict = f" {result['event']}" if outcome == "ok" else ""
    detail = (result or {}).get("detail") if outcome == "ok" else err
    core.event(c, job, f"L{lid}", kind, f"u{u['seq']} step {u['role']} {outcome}{verdict}"
               + (f": {core.tail(detail, 3)}" if detail else ""))
    step_after(c, lid, c.execute("SELECT * FROM loop_units WHERE id=?", (u["id"],)).fetchone(), outcome, result)
