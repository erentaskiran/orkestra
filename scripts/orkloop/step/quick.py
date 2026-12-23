"""The quick check of a loop: loop.quick_check, a command of the project such as its linter, before ACCEPT and the suite.

Exit 0 passes and exit 1 is a finding. Any other end says that the command itself did not work: that is no verdict on
the code, so it fails the step and starts no green round."""
import os

from . import redphase
from .failure import failure_excerpt
from ..loop import store
from ..state import core


LIMIT_MIN = 10
LINES = 60
NOTE = """Before you end this round, run this command at the top of the worktree. When it exits 1, repair what it reports and
run it again, until it exits 0. What it prints with exit 0 is information and needs no repair:

{cmd}

Verify runs the same command first: exit 1 there is a finding and costs a blocked round. Any other exit code but 0 means
that the command itself does not work here: change nothing for that, and give its output in the summary."""


def command(cfg, base):
    """The quick check with {base} replaced by the commit base, "" without one. A loop of an older ork has no such key."""
    cmd = cfg.get("loop.quick_check", "unset").strip()
    return "" if cmd == "unset" else cmd.replace("{base}", base or "{base}")


def note(cfg, base):
    """The QUICK CHECK section of a green prompt, "" without a quick check."""
    cmd = command(cfg, base)
    return cmd and NOTE.format(cmd=cmd)


def finding(c, ctx, trial):
    """Run the quick check in trial as a suite step command, for at most LIMIT_MIN minutes, less when loop.step_timeout_min
    is lower: None when it passes or there is none, else the finding with its output. Failed when it did not work."""
    own = ctx["cfg"]
    limit = min(LIMIT_MIN, float(own["loop.step_timeout_min"]))
    cmd = command(own, core.get_attempt(c, ctx["loop"]["attempt"])["base_sha"])
    if not cmd:
        return None
    ctx["cfg"] = dict(own, **{"loop.step_timeout_min": str(limit)})
    try:
        k, rc = redphase.step_cmd(ctx, "suite", trial, cmd)
    finally:
        ctx["cfg"] = own
    if rc == 0:
        return None
    d = os.path.join(ctx["unit"]["dir"], f"c{k}")
    printed, errors = (store.loop_read(d, name) or "" for name in ("out.json", "err.log"))
    if rc == 1 and (printed + errors).strip() and (printed or not errors.startswith("bwrap: ")):
        return f"the quick check failed (exit 1):\n$ {cmd}\n{failure_excerpt(printed + errors, tail_lines=LINES)[1]}"
    said = failure_excerpt(printed + errors, tail_lines=3)[1] or "no output"
    raise core.Failed(f"loop.quick_check did not work (exit {'-' if rc is None else rc}; 0 passes, 1 with output is a "
                      f"finding, 124 is the limit of {limit:g} min): {said}; see {d}")
