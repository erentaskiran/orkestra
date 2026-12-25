"""Frees the claim of an issue (forge/issue_claim) once the loop of ork issue is done or cancelled.

A tick only writes an outbox row for each loop that still owes it; the post step asks origin, without the state lock. While
origin does not let ork free the claim, a new row follows each failed one until GIVE_UP_S after the first."""
import json

from . import issue, post, store
from ..forge import issue_claim
from ..state import core


KIND = "issue-free"
AGAIN_S, GIVE_UP_S = 1800, 7 * 86400


def due(c):
    """(loop id, payload) of the outbox rows to add now: one for each ended loop without a row, and after a row that failed
    for the last time the next one AGAIN_S after its last wait, which makes about one row, so five tries, an hour."""
    now, out = store.loop_clock(), []
    for r in c.execute("SELECT l.id, o.next_at, o.payload FROM loops l JOIN issue_runs i ON i.job=l.job AND i.n=l.n"
                       " LEFT JOIN (SELECT loop, MAX(id) AS id FROM outbox WHERE kind=? GROUP BY loop) x ON x.loop=l.id"
                       " LEFT JOIN outbox o ON o.id=x.id WHERE l.state IN ('done', 'cancelled')"
                       " AND (o.id IS NULL OR o.state='failed') ORDER BY l.id", (KIND,)):
        since = json.loads(r["payload"])["since"] if r["payload"] else post.clock()
        if r["payload"] and not store.loop_epoch(r["next_at"]) + AGAIN_S <= now < store.loop_epoch(since) + GIVE_UP_S:
            continue
        out.append((r["id"], {"since": since, "told": bool(r["payload"]), "outbox_failed": True}))
    return out


def add_rows(c):
    """Run under the state lock, and only when due found something without it."""
    for lid, payload in due(c):
        post.outbox_add(c, KIND, lid, payload)


def _issue_of(c, lid):
    """(loop, checkout of its job, issue_runs row) of loop lid."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
    return loop, core.get_job(c, loop["job"])["repo"], issue.run_of(c, loop["job"], loop["n"])


def free(c, r):
    """post.step_post's handler of an issue-free row: (detail, None)."""
    loop, repo, run = _issue_of(c, r["loop"])
    with issue_claim.lock():
        other = issue.loop_at_work(c, {run["repo"], issue._slug(repo)}, run["number"])
        if other:
            return f"L{loop['id']}: the claim of issue #{run['number']} stays, L{other} works on it", None
        issue_claim.free(repo, run["number"])
    return f"L{loop['id']}: this ork has no claim of issue #{run['number']} any more", None


post.OUTBOX_KINDS[KIND] = free


def tell(c, r, detail):
    """post.row_failed's hook for a row that failed for the last time. The person is told once; later rows go on trying."""
    if json.loads(r["payload"])["told"]:
        return
    loop, repo, run = _issue_of(c, r["loop"])
    post.outbox_add(c, "notify", loop["id"], {
        "loop": loop["id"], "reason": "claim-stays",
        "text": f"L{loop['id']} {loop['job']} T{loop['n']} is {loop['state']}, but ork could not make sure that its "
                f"claim of issue #{run['number']} is gone; a loop that an ork before 0.8.0 started may have none. ork tries for "
                f"seven days. {issue_claim.own_way_out(repo, run['number'])}. "
                f"{core.tail(detail, 3)}"})


post.OUTBOX_FAILED[KIND] = tell
