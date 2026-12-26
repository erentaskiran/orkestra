"""What a loop came to, for ork snapshot: the tests that fail, why it ended and where its findings stand. Pure: rows in,
values out."""
import json
import math

from . import store
from ..round import inputs


FINDINGS_MOST = 20
FAILING_WHY = {
    "max-rounds": "{blocked} of its rounds were blocked, as many as it may have",
    "max-total-rounds": "It used {rounds} rounds, as many as it may have",
    "loop-usd": "It used its {usd} USD",
}
WHY = {
    "max-challenges": "Its brief was challenged as often as it may be and still did not hold",
    "failed-ci": "The checks of its pull request failed",
    "ci-missing": "The checks that its pull request needs did not show up",
    "red-suite": "The checks failed on the newest version of the base branch",
    "conflict": "Its change conflicts with the newest version of the base branch",
    "refused-5-times": "The merge of its change was refused 5 times",
    "start-refused": "It was not allowed to start",
    "question": "It waits for an answer to a question",
    "not-for-a-loop": "Its issue is not something that a loop can do",
    "request-gap": "Its change does not do all that was asked for",
    "cannot-tell": "Nobody could tell whether its change does what was asked for",
    "merge-wait-max": "It waited too long to be merged",
    "invalid-twice": "A round gave an answer that could not be used, two times in a row",
    "lost-twice": "A step or round was lost two times in a row",
    "timeout-twice": "A step or round ran out of time two times in a row",
    "budget-hit-twice": "A round used all the money it may use, two times in a row",
    "policy": "The model provider refused the work under its usage rules",
    "no-sandbox": "The sandbox could not be started on this machine",
    "git-tamper": "The git setup of its worktree was changed",
    "secret-in-diff": "Its change holds what looks like a secret",
    "readonly-violation": "A round that is allowed only to read has changed files",
    "provider-wait-max": "It waited too long for the model provider",
    "failed-twice": "A step or round failed two times in a row",
    "worktree-missing": "Its worktree is gone",
    "pr-closed": "Its pull request was closed without a merge",
    "merge-not-counted": "Its pull request was merged in a way that ork does not count",
    "loop-error": "An error inside ork stopped it",
}
UNKNOWN_WHY = "It stopped for a reason that this version of ork does not know"


def _number(value):
    return value if isinstance(value, (int, float)) and math.isfinite(value) else 0


def failing_of(stored, newest):
    """(failing, failing_more) of loops.failing, which counts only while the commit it was recorded at is the newest."""
    try:
        found = json.loads(stored)
        if found["at"] != newest or not isinstance(found["ids"], list):
            return None, None
        return [str(x) for x in found["ids"]], int(found["more"])
    except (TypeError, ValueError, KeyError, RecursionError):
        return None, None


def ended_why(r, failing, more):
    """One sentence of ork about what stopped a parked or cancelled loop, None for any other. Who cancelled a loop is
    recorded nowhere, so the sentence names nobody."""
    if r["state"] == "cancelled":
        return "It was cancelled."
    if r["state"] != "parked":
        return None
    reason = r["park_reason"] if isinstance(r["park_reason"], str) else ""
    if reason not in FAILING_WHY:
        return WHY.get(reason, UNKNOWN_WHY) + "."
    usd = f"{_number(r['usd']):.2f}".rstrip("0").rstrip(".")
    text = FAILING_WHY[reason].format(blocked=_number(r["blocked_rounds"]), rounds=_number(r["total_rounds"]), usd=usd)
    count = 0 if failing is None else len(failing) + more
    if count:
        text += f"; {count} {'test still fails' if count == 1 else 'tests still fail'}"
    return text + "."


def findings_of(stored, units):
    """The rows of the blocking findings in loops.findings, the newest review first; None when an accepted review ran
    and nothing of what it said can be read."""
    rounds = [u for u in units if u["kind"] == "round" and u["outcome"] == "ok"]
    found = inputs.stored_findings(stored)
    if found is None:
        return None if any(u["role"] == "review" for u in rounds) else []
    ends = {u["seq"]: store.epoch(u["ended"]) for u in rounds}
    work = [(u["seq"], ends[u["seq"]]) for u in rounds if u["role"] == "green"]
    reviews = []
    for x in sorted(found, key=lambda x: x["seq"]):
        if ends.get(x["seq"]) is not None:
            reviews.append((x["seq"], [f for f in x["rows"] if f["id"] not in x["dismissed"]]))
    last = {(f["id"], f["text"]): i for i, (_, held) in enumerate(reviews) for f in held}

    def repaired(i):
        if i + 1 == len(reviews):
            return None
        before, after = reviews[i][0], reviews[i + 1][0]
        between = [end for seq, end in work if before < seq < after and end is not None]
        return between[-1] if between else ends[after]

    rows = [{"round": seq, "at": ends[seq], "text": f["text"], "file": f["file"], "line": f["line"],
             "repaired": repaired(last[f["id"], f["text"]])}
            for seq, held in reversed(reviews) for f in held]
    return rows[:FINDINGS_MOST]
