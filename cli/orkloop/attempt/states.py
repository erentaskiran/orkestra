"""The attempt states, the moves between them, unverify and unapprove."""
from . import create
from ..state import core
from ..state.core import Refused, get_attempt, now


TAKEN_BACK = "approval taken back: "


def move(c, a, new, note=None):
    old = a["state"]
    if new != old and new not in create.FLOW[old]:
        raise Refused(f"{a['id']}: {old} -> {new} is not allowed")
    c.execute("UPDATE attempts SET state=?, note=COALESCE(?, note), updated=? WHERE id=?",
              (new, note, now(), a["id"]))
    core.event(c, a["job"], a["id"], new, note or "")


def unverify(c, aid, head):
    """A failed verify of head takes an earlier pass back (#361): a verified, approved or pr_open attempt is live
    again, so it needs a passing verify and a new review before it can land."""
    at = get_attempt(c, aid)
    if at["state"] in ("verified", "approved", "pr_open"):
        move(c, at, "live", f"verify failed at {head[:12]}")


def unapprove(c, aid, lid, what):
    """A review or acceptance of loop lid that does not pass takes an earlier approval back (#487): an approved or
    pr_open attempt is only verified again, which no merge accepts. Its PR stays open; the next pass approves it. what
    is the event, the unit and the head."""
    at = get_attempt(c, aid)
    if at["state"] in ("approved", "pr_open"):
        move(c, at, "verified", f"{TAKEN_BACK}{what}; ork loop show L{lid} tells more. The loop repairs it, or goes on "
                                f"with ork loop resume L{lid} when it is parked; by hand: ork review {aid}")


def by_hand(row, lid):
    """Whether row, a reviews row or None, is a block that a person recorded with ork review: loop lid writes its own ones
    with its unit as the thread, and a judge rules only on those (#576)."""
    return bool(row) and row["verdict"] == "block" and not (row["thread"] or "").startswith(f"L{lid} u")


def way_on(at):
    """What to run after a refusal to land: ork verify for a blocked attempt, else taken_back."""
    if at["state"] == "review_block":
        return f"ork verify {at['id']} verifies it again"
    return taken_back(at)


def taken_back(at):
    """Why the attempt is not approved any more and what to run, "" when unapprove did not move it last."""
    note = at["note"] or ""
    return note if at["state"] == "verified" and note.startswith(TAKEN_BACK) else ""
