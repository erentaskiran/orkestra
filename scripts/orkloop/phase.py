"""ork loop: phase machine (design §3). Pure: loop_transition maps a loop dict and an event to the next."""
from .config import LOOP_KEYS
from .core import Refused, Usage

LOOP_PHASES = ("start", "contract", "red", "green", "verify", "review", "judge", "acceptance", "land",
               "distill", "done")
# Events (the outcome a unit or step reports; the caller records open_blockers and resolves
# loop.tdd=auto into loop["tdd"] before calling):
#   started            start step done (attempt-new + baseline)
#   start-refused      attempt-new refused (design §14)
#   contract-done      contract result accepted
#   question           contract or green returned status question
#   red-done           red round and its commit/redcheck steps passed
#   green-done         green result without disputes
#   green-disputes     green result disputing open blockers (E2)
#   green-blocked      green returned status blocked (Q9)
#   verify-pass / verify-fail
#   review-pass        clears open_blockers
#   review-block
#   acceptance-met / acceptance-not-met / acceptance-cannot-tell
#   judged             judge rulings applied; open_blockers holds the upheld findings
#   merged             land: PR merged or local merge done
#   merge-pending      land: PR open or CI pending -> state waiting:merge
#   land-conflict / land-suite-red / land-ci-failed / merge-wait-max / land-refused
#                      land failures that park (land-refused: 5 identical unclassified refusals)
#   distilled          distill round done
#   resume, resume:<phase>   ork loop resume [--phase p] on a parked loop
#   any of LOOP_PARK_ANYWHERE   park from every phase but done
# Targets: a phase; "B" (blocked round, BLOCKED_EDGES); "park:<reason>"; "wait:merge".
# Guards (LOOP_GUARDS) are tried in order; None always holds.
PHASE_EDGES = {
    ("start", "started"): ((None, "contract"),),
    ("start", "start-refused"): ((None, "park:start-refused"),),
    ("contract", "contract-done"): (("tdd", "red"), (None, "green")),
    ("contract", "question"): ((None, "park:question"),),
    ("red", "red-done"): ((None, "green"),),
    ("green", "green-done"): ((None, "verify"),),
    ("green", "green-disputes"): ((None, "judge"),),
    ("green", "green-blocked"): ((None, "B"),),
    ("green", "question"): ((None, "park:question"),),
    ("verify", "verify-pass"): ((None, "review"),),
    ("verify", "verify-fail"): ((None, "B"),),
    ("review", "review-pass"): (("acceptance", "acceptance"), (None, "land")),
    ("review", "review-block"): ((None, "B"),),
    ("acceptance", "acceptance-met"): ((None, "land"),),
    ("acceptance", "acceptance-not-met"): ((None, "B"),),
    ("acceptance", "acceptance-cannot-tell"): ((None, "park:cannot-tell"),),
    ("judge", "judged"): (("no-blockers", "verify"), ("below-max", "green"), (None, "park:max-rounds")),
    ("land", "merged"): ((None, "distill"),),
    ("land", "merge-pending"): ((None, "wait:merge"),),
    ("land", "land-conflict"): ((None, "park:conflict"),),
    ("land", "land-suite-red"): ((None, "park:red-suite"),),
    ("land", "land-ci-failed"): ((None, "park:failed-ci"),),
    ("land", "merge-wait-max"): ((None, "park:merge-wait-max"),),
    ("land", "land-refused"): ((None, "park:refused-5-times"),),
    ("distill", "distilled"): ((None, "done"),),
}
# B: blocked_rounds += 1, then the first guard that holds (on the incremented counter).
BLOCKED_EDGES = (("below-max", "green"), ("judge-due", "judge"), (None, "park:max-rounds"))
# event (also the park_reason) -> the design §3 "anywhere" condition it reports
LOOP_PARK_ANYWHERE = {
    "max-total-rounds": "total_rounds >= max_total_rounds", "loop-usd": "usd >= budget.loop_usd",
    "invalid-twice": "invalid twice", "lost-twice": "lost twice", "timeout-twice": "timeout twice",
    "budget-hit-twice": "budget-hit twice", "policy": "policy", "no-sandbox": "no-sandbox",
    "git-tamper": "git-tamper", "secret-in-diff": "secret-in-diff", "readonly-violation": "readonly-violation",
    "provider-wait-max": "provider wait > provider_wait_max_h", "failed-twice": "failed twice",
}


def _loop_tdd(loop, cfg):
    v = cfg.get("loop.tdd", LOOP_KEYS["loop.tdd"][0])
    if v == "auto":
        if "tdd" not in loop:
            raise Usage("loop.tdd is auto and the start step has not resolved it (loop['tdd'])")
        return bool(loop["tdd"])
    return v == "on"


def _loop_max(cfg):
    return int(cfg.get("loop.max_rounds", LOOP_KEYS["loop.max_rounds"][0]))


LOOP_GUARDS = {
    None: lambda loop, cfg: True,
    "tdd": _loop_tdd,
    "acceptance": lambda loop, cfg: cfg.get("loop.acceptance", LOOP_KEYS["loop.acceptance"][0]) == "on",
    "no-blockers": lambda loop, cfg: not loop.get("open_blockers"),
    "below-max": lambda loop, cfg: loop.get("blocked_rounds", 0) < _loop_max(cfg),
    "judge-due": lambda loop, cfg: bool(loop.get("open_blockers")) and not loop.get("judged_at_max"),
}


def _loop_pick(edges, loop, cfg):
    return next(target for guard, target in edges if LOOP_GUARDS[guard](loop, cfg))


def loop_transition(loop, event, cfg):
    """Pure: the loop dict after event (a new dict; loop is not changed), or Refused (exit 3) for an
    edge design §3 does not draw. loop: phase, state, blocked_rounds, judged_at_max, open_blockers
    (list), reached (phases reached so far), tdd (bool, once the start step resolved loop.tdd=auto).
    cfg: key -> value (LOOP_KEYS defaults for missing keys)."""
    phase, state = loop.get("phase"), loop.get("state")
    if phase == "done" or state in ("done", "cancelled"):
        raise Refused(f"loop is {state or phase}: no transition")
    new = dict(loop)
    new["reached"] = list(loop.get("reached") or [phase])
    if state == "parked":
        if event == "resume":
            target = phase
        elif event.startswith("resume:"):
            target = event.split(":", 1)[1]
            if target not in LOOP_PHASES or target == "done" or target not in new["reached"] + [phase]:
                raise Refused(f"resume --phase {target}: not a phase this loop has reached")
        else:
            raise Refused(f"loop is parked in {phase}; only ork loop resume moves it")
        new.update(phase=target, state="running", park_reason=None)
        return new
    if event in LOOP_PARK_ANYWHERE:
        target = "park:" + event
    elif (phase, event) in PHASE_EDGES:
        if event == "review-pass":
            new["open_blockers"] = []
        if event == "judged" and loop.get("blocked_rounds", 0) >= _loop_max(cfg):
            new["judged_at_max"] = 1
        target = _loop_pick(PHASE_EDGES[(phase, event)], new, cfg)
        if target == "B":
            new["blocked_rounds"] = loop.get("blocked_rounds", 0) + 1
            target = _loop_pick(BLOCKED_EDGES, new, cfg)
    else:
        raise Refused(f"no edge from {phase} on {event} (design §3)")
    if target.startswith("park:"):
        new.update(state="parked", park_reason=target[5:])
    elif target == "wait:merge":
        new["state"] = "waiting:merge"
    else:
        new["phase"] = target
        new["state"] = "done" if target == "done" else ("paused" if state == "paused" else "running")
        if target not in new["reached"]:
            new["reached"].append(target)
    return new
