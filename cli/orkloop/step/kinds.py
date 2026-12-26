"""The table of step kinds and ork loop step."""
import json
import os
import re

from . import briefing, land, loose, proofrun, recheck, redphase, sync, trial, verify
from ..loop import post, store
from ..state import core, schema
from ..loop.post import profile_cfg
from ..state.core import Usage
from .commit import step_commit
from .start import step_start
from .steps import loop_common


def args_loop_step(ls):
    y = ls.add_parser("step", help="run one step unit of a loop (the runner launches it in orksteps.slice)")
    y.add_argument("loop", help="L<id>, or R for a recheck, loose for a trial"); y.add_argument("kind", choices=sorted(STEP_KINDS))
    y.add_argument("--unit", type=int, required=True, help="the step's seq (its unit dir u<seq>)")
    y.set_defaults(f=cmd_step)


def cmd_step(a):
    """`ork loop step`: the post, recheck and loose kinds here (their units belong to no loop), every other kind in steps."""
    names = {"post": ("L0", "0"), "recheck": ("R",), "loose": ("loose",)}.get(a.kind)
    if names is None:
        return cmd_loop_step(a)
    if a.loop not in names:
        raise Usage(f"a {a.kind} step belongs to no loop: run it as {names[0]}")
    c = schema.db()
    u = c.execute("SELECT * FROM loop_units WHERE loop IS NULL AND kind='step' AND role=? AND seq=?",
                  (a.kind, a.unit)).fetchone()
    if u is None:
        raise Usage(f"no {a.kind} step u{a.unit}")
    print(json.dumps(STEP_KINDS[a.kind](c, {"unit": u, "cfg": profile_cfg(c)})))


STEP_KINDS = {"start": step_start, "commit": step_commit, "collect": proofrun.step_collect,
              "setup": redphase.step_setup, "redcheck": redphase.step_redcheck, "verify": verify.step_verify,
              "proofs": proofrun.step_proofs, "land": land.step_land, "trial": trial.step_trial,
              "sync": sync.step_sync, "post": post.step_post, "recheck": recheck.step_recheck, "loose": loose.step_loose,
              "briefcheck": briefing.step_briefcheck, "wrong": briefing.step_wrong}


def cmd_loop_step(a):
    m = re.fullmatch(r"L?([0-9]+)", a.loop)
    if not m:
        raise Usage(f"expected a loop id like L3, got {a.loop!r}")
    lid = int(m.group(1))
    c = schema.db()
    u = c.execute("SELECT * FROM loop_units WHERE loop=? AND seq=? AND kind='step'", (lid, a.unit)).fetchone()
    if u is None or u["role"] != a.kind:
        raise Usage(f"L{lid} has no {a.kind} step u{a.unit}")
    loop = store.loop_pin(c, c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone())
    ctx = {"loop": loop, "unit": u, "cfg": store.loop_cfg(c, loop), "common": loop_common(c, loop),
           "pkg": os.path.join(os.path.abspath(core.STATE), "pkgcache",
                               os.path.basename(core.get_job(c, loop["job"])["repo"]))}
    if a.kind != "start":
        if not loop["attempt"]:
            raise Usage(f"L{lid} has no attempt: the {a.kind} step needs the loop worktree")
        ctx["wt"] = core.get_attempt(c, loop["attempt"])["wt"]
    print(json.dumps(STEP_KINDS[a.kind](c, ctx)))
