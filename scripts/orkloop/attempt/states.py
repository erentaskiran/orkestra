"""The attempt states, the moves between them, unverify."""
from . import create
from ..state import core
from ..state.core import Refused, get_attempt, now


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
