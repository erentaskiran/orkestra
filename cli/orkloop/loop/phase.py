"""ork loop: phase machine (design §3). Pure: loop_transition maps a loop dict and an event to the next."""
from ..state.config import LOOP_KEYS
from ..state.core import Refused, Usage


LOOP_PHASES = ("start", "brief", "challenge", "contract", "red", "green", "verify", "review", "judge", "acceptance", "land",
               "sync", "distill", "done")
STAGES = {"start": "plan", "brief": "plan", "challenge": "plan", "contract": "plan", "red": "build", "green": "build",
          "verify": "check", "review": "review", "judge": "review", "acceptance": "review", "land": "merge",
          "sync": "merge", "distill": "merge", "done": "merge"}
MOST_CHALLENGES = 3
PHASE_EDGES = {
    ("start", "started"): (("brief", "brief"), (None, "contract")),
    ("start", "start-refused"): ((None, "park:start-refused"),),
    ("brief", "brief-done"): (("challenge", "challenge"), (None, "contract")),
    ("brief", "question"): ((None, "park:question"),),
    ("brief", "brief-no"): ((None, "park:not-for-a-loop"),),
    ("challenge", "challenge-pass"): ((None, "contract"),),
    ("challenge", "challenge-block"): (("challenge-left", "brief"), (None, "park:max-challenges")),
    ("contract", "contract-done"): (("tdd", "red"), (None, "green")),
    ("contract", "question"): ((None, "park:question"),),
    ("red", "red-done"): ((None, "green"),),
    ("green", "green-done"): ((None, "verify"),),
    ("green", "green-disputes"): ((None, "judge"),),
    ("green", "green-blocked"): ((None, "B"),),
    ("green", "question"): ((None, "park:question"),),
    ("verify", "verify-pass"): ((None, "review"),),
    ("verify", "verify-fail"): ((None, "B"),),
    ("verify", "verify-fail-again"): ((None, "B"),),
    ("verify", "verify-unchanged"): ((None, "land"),),
    ("review", "review-pass"): (("acceptance", "acceptance"), (None, "land")),
    ("review", "review-block"): ((None, "B"),),
    ("acceptance", "acceptance-met"): ((None, "land"),),
    ("acceptance", "acceptance-not-met"): ((None, "B"),),
    ("acceptance", "acceptance-request-gap"): ((None, "park:request-gap"),),
    ("acceptance", "acceptance-look-again"): ((None, "acceptance"),),
    ("acceptance", "acceptance-cannot-tell"): ((None, "park:cannot-tell"),),
    ("judge", "judged"): (("no-blockers", "verify"), ("below-max", "green"), (None, "park:max-rounds")),
    ("land", "merged"): ((None, "distill"),),
    ("land", "merge-pending"): ((None, "wait:merge"),),
    ("land", "trial-due"): ((None, "land"),),
    ("land", "trial-pass"): ((None, "land"),),
    ("land", "land-conflict"): (("below-max-syncs", "sync"), (None, "park:conflict")),
    ("land", "land-suite-red"): (("below-max-syncs", "sync"), (None, "park:red-suite")),
    ("sync", "synced"): ((None, "verify"),),
    ("sync", "sync-conflict"): ((None, "green"),),
    ("land", "land-ci-red"): (("round-left", "B"), (None, "park:failed-ci")),
    ("land", "land-ci-failed"): ((None, "park:failed-ci"),),
    ("land", "land-ci-went-away"): ((None, "review"),),
    ("land", "land-ci-missing"): ((None, "park:ci-missing"),),
    ("land", "merge-wait-max"): ((None, "park:merge-wait-max"),),
    ("land", "land-refused"): ((None, "park:refused-5-times"),),
    ("land", "pr-closed"): ((None, "park:pr-closed"),),
    ("land", "merge-not-counted"): ((None, "park:merge-not-counted"),),
    ("distill", "distilled"): ((None, "done"),),
}
BLOCKED_EDGES = (("below-max", "green"), ("judge-due", "judge"), (None, "park:max-rounds"))
LOOP_PARK_ANYWHERE = {
    "max-total-rounds": "total_rounds >= max_total_rounds", "loop-usd": "usd >= budget.loop_usd",
    "invalid-twice": "invalid twice", "lost-twice": "lost twice", "timeout-twice": "timeout twice",
    "budget-hit-twice": "budget-hit twice", "policy": "policy", "no-sandbox": "no-sandbox",
    "git-tamper": "git-tamper", "secret-in-diff": "secret-in-diff", "readonly-violation": "readonly-violation",
    "provider-wait-max": "provider wait > provider_wait_max_h", "failed-twice": "failed twice",
    "worktree-missing": "worktree-missing",
}
LESSONS_LOST = ("max-total-rounds", "loop-usd", "budget-hit-twice", "invalid-twice", "timeout-twice", "failed-twice",
                "worktree-missing")


def _loop_tdd(loop, cfg):
    v = cfg.get("loop.tdd", LOOP_KEYS["loop.tdd"][0])
    if v == "auto":
        if "tdd" not in loop:
            raise Usage("loop.tdd is auto and the start step has not resolved it (loop['tdd'])")
        return bool(loop["tdd"])
    return v == "on"


def _loop_max(cfg):
    return int(cfg.get("loop.max_rounds", LOOP_KEYS["loop.max_rounds"][0]))


def _below_max_syncs(loop, cfg):
    return loop.get("syncs", 0) < int(cfg.get("loop.max_syncs", LOOP_KEYS["loop.max_syncs"][0]))


LOOP_GUARDS = {
    None: lambda loop, cfg: True,
    "brief": lambda loop, cfg: bool(loop.get("brief")),
    "challenge": lambda loop, cfg: bool(loop.get("challenge")),
    "challenge-left": lambda loop, cfg: loop.get("challenges", 0) < MOST_CHALLENGES,
    "tdd": _loop_tdd,
    "acceptance": lambda loop, cfg: (cfg.get("loop.acceptance", LOOP_KEYS["loop.acceptance"][0]) == "on"
                                     and not loop.get("from_land")),
    "no-blockers": lambda loop, cfg: not loop.get("open_blockers"),
    "below-max": lambda loop, cfg: loop.get("blocked_rounds", 0) < _loop_max(cfg),
    "round-left": lambda loop, cfg: loop.get("blocked_rounds", 0) + 1 < _loop_max(cfg),
    "below-max-syncs": _below_max_syncs,
    "judge-due": lambda loop, cfg: bool(loop.get("open_blockers")) and not loop.get("judged_at_max"),
}


def _loop_pick(edges, loop, cfg):
    return next(target for guard, target in edges if LOOP_GUARDS[guard](loop, cfg))


def _resume_target(loop, event, reached):
    """The phase in which a parked loop goes on. While a challenge has open findings a brief round comes first, and a
    challenge never follows start or brief without a brief that passed: the committed test may prove nothing. Past the
    findings of max-challenges a person can go on to contract, which carries them (inputs.open_findings)."""
    phase, blocked = loop["phase"], bool(loop.get("open_blockers"))
    if event == "resume":
        return "brief" if phase == "challenge" and blocked else phase
    if not event.startswith("resume:"):
        raise Refused(f"loop is parked in {phase}; only ork loop resume moves it")
    target = event.split(":", 1)[1]
    if (phase, loop.get("park_reason"), target) == ("challenge", "max-challenges", "contract"):
        return target
    if target not in LOOP_PHASES or target == "done" or target not in reached + [phase]:
        raise Refused(f"resume --phase {target}: not a phase this loop has reached")
    if target == "challenge" and (blocked or phase in ("start", "brief")):
        raise Refused("resume --phase challenge: a brief round comes first; use --phase brief")
    return target


def _resume_blockers(loop, target):
    """The open blockers of a parked loop that goes on in target. The contract takes over the findings of a challenge as
    carried ones; a new brief round ends the carried ones, so it gets them here when nothing else is open."""
    if (loop["phase"], target) == ("challenge", "contract"):
        return []
    return loop.get("open_blockers") or (target in ("start", "brief") and loop.get("carried")) or []


def loop_transition(loop, event, cfg):
    """Pure: the loop dict after event (a new dict; loop is not changed), or Refused (exit 3) for an
    edge design §3 does not draw. loop: phase, state, blocked_rounds, judged_at_max, open_blockers
    (list), reached (phases reached so far), tdd (bool, once the start step resolved loop.tdd=auto), brief (bool: a brief
    round follows the start step), challenge (bool: a challenge round follows a brief that passed), challenges (how many of
    them were accepted), carried (inputs.open_findings).
    A loop in distill has merged, so an event of LESSONS_LOST ends it without its lessons (lessons_lost) instead of parking.
    cfg: key -> value (LOOP_KEYS defaults for missing keys)."""
    phase, state = loop.get("phase"), loop.get("state")
    if phase == "done" or state in ("done", "cancelled"):
        raise Refused(f"loop is {state or phase}: no transition")
    new = dict(loop)
    new["reached"] = list(loop.get("reached") or [phase])
    if state == "parked":
        target = _resume_target(loop, event, new["reached"])
        new.update(phase=target, state="running", park_reason=None, open_blockers=_resume_blockers(loop, target))
        return new
    if phase == "distill" and event in LESSONS_LOST:
        target, new["lessons_lost"] = "done", event
    elif event in LOOP_PARK_ANYWHERE:
        target = "park:" + event
    elif (phase, event) in PHASE_EDGES:
        if event in ("review-pass", "brief-done", "challenge-pass"):
            new["open_blockers"] = []
        if event == "judged" and loop.get("blocked_rounds", 0) >= _loop_max(cfg):
            new["judged_at_max"] = 1
        target = _loop_pick(PHASE_EDGES[(phase, event)], new, cfg)
        if target == "B":
            new["blocked_rounds"] = loop.get("blocked_rounds", 0) + 1
            target = _loop_pick(BLOCKED_EDGES, new, cfg)
            if event == "verify-fail-again" and target == "green":
                target = "verify"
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
