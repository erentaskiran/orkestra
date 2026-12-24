"""Takes back the auto-merge or the merge queue entry that ork left on GitHub once its attempt is not approved any more, or
once its loop parked because the work may not be merged.

That ork left one is told by the events of the attempt alone, so one that a person made stays. A tick only writes an outbox
row; the post step asks GitHub, without the state lock."""
import json

from . import post, store
from ..attempt import create
from ..forge import pull
from ..state import core
from ..state.core import Failed, get_attempt, get_job


KIND, DONE = "takeback", "merge-taken-back"
AUTO, CALLED = "auto-merge", "merge-called"
APPROVED = ("approved", "pr_open", "merged")
LOST = [s for s in create.FLOW if s not in APPROVED]
UNFIT = ("conflict", "red-suite", "failed-ci", "ci-missing", "refused-5-times")
AGAIN_S, GIVE_UP_S = 1800, 7 * 86400
WAITS = "query($id:ID!){node(id:$id){... on PullRequest{state isInMergeQueue autoMergeRequest{enabledAt}}}}"
ENDS = {"isInMergeQueue": ("merge queue entry", "mutation($id:ID!){dequeuePullRequest(input:{id:$id}){clientMutationId}}"),
        "autoMergeRequest": ("auto-merge",
                             "mutation($id:ID!){disablePullRequestAutoMerge(input:{pullRequestId:$id}){clientMutationId}}")}


def owed(c, aid=None):
    """The merges that ork left on GitHub and has to take back, of attempt aid or of all: id, job, pr and state of the
    attempt, and event, the rowid of the newest event that says so. An older ork's auto-merge always; else the attempt is
    not approved, or was not for a while since that event, or its loop is parked for a reason in UNFIT and parked after
    that event. A new park reason that says the work may not be merged belongs in UNFIT. One pass over events, which has
    no index, in every tick."""
    marks, unfit = ",".join("?" * len(LOST)), ",".join("?" * len(UNFIT))
    return c.execute(
        "WITH e AS MATERIALIZED (SELECT ref,"
        " MAX(CASE WHEN kind IN (?, ?, 'merge-waiting') THEN rowid END) AS at,"
        " MAX(CASE WHEN kind=? THEN rowid END) AS auto,"
        " MAX(CASE WHEN kind IN ('merged', ?) THEN rowid END) AS ended,"
        f" MAX(CASE WHEN kind IN ({marks}) THEN rowid END) AS lost,"
        " MAX(CASE WHEN kind='parked' THEN rowid END) AS parked"
        f" FROM events WHERE (kind IN (?, ?, 'merged', ?, {marks}) OR kind='merge-waiting' AND detail=?)"
        " AND ref=COALESCE(?, ref) OR kind='parked' GROUP BY ref)"
        " SELECT a.id, a.job, a.pr, a.state, e.at AS event FROM e JOIN attempts a ON a.id=e.ref JOIN jobs j ON j.id=a.job"
        f" LEFT JOIN loops l ON l.attempt=a.id AND l.state='parked' AND l.park_reason IN ({unfit})"
        " LEFT JOIN e AS p ON p.ref='L' || l.id"
        " WHERE e.at>COALESCE(e.ended, 0) AND a.pr IS NOT NULL AND j.landing IS NOT 'gitea'"
        " AND (e.auto=e.at OR e.lost>e.at OR p.parked>e.at OR a.state NOT IN (?, ?, ?)) ORDER BY e.at",
        (AUTO, CALLED, AUTO, DONE, *LOST, AUTO, CALLED, DONE, *LOST, pull.QUEUED, aid, *UNFIT, *APPROVED)).fetchall()


def due(c):
    """The payloads of the outbox rows to add now: none for an attempt whose row is pending, and after a row that failed
    for the last time none for the same event until AGAIN_S after its last wait, which makes about one row an hour, and
    none at all from GIVE_UP_S after since, the time of the first row for that event. A row of an older ork has no since,
    so the time starts with the row that follows it."""
    rows = owed(c)
    last = {json.loads(r["payload"])["attempt"]: r for r in
            c.execute("SELECT * FROM outbox WHERE kind=? ORDER BY id", (KIND,))} if rows else {}
    out = []
    for r in rows:
        old = last.get(r["id"])
        p = json.loads(old["payload"]) if old else {}
        again = old and old["state"] == "failed" and p["event"] == r["event"]
        since = p.get("since") if again else None
        if old and old["state"] == "pending" or \
                again and store.loop_clock() < store.loop_epoch(old["next_at"]) + AGAIN_S or \
                since and store.loop_clock() >= store.loop_epoch(since) + GIVE_UP_S:
            continue
        out.append({"attempt": r["id"], "pr": r["pr"], "event": r["event"], "told": bool(again),
                    "since": since or post.clock(), "outbox_failed": True})
    return out


def add_rows(c):
    """Run under the state lock, and only when due found something without it."""
    for payload in due(c):
        post.outbox_add(c, KIND, None, payload)


def ask(job, n, read, *args):
    """What read finds in GitHub's JSON answer about PR n; Failed when it is not there."""
    code, out = pull.gh(*args, repo=job["repo"], check=False)
    try:
        return read({} if code else json.loads(out))
    except (ValueError, KeyError, TypeError):
        raise Failed(f"PR #{n} cannot be read: {pull.first_line(out)}")


def graphql(node, query):
    return "api", "graphql", "-f", f"id={node}", "-f", f"query={query}"


def look(job, n, node):
    """(state of the pull request, the keys of ENDS that wait on it while it is open)."""
    return ask(job, n, lambda d: (d["data"]["node"]["state"], [
        key for key in ENDS if d["data"]["node"][key] and d["data"]["node"]["state"] == "OPEN"]), *graphql(node, WAITS))


def take_back(c, r):
    """post.step_post's handler of a takeback row: (detail, after(c)). Whether the merge is still owed back is asked again
    here and right before GitHub is changed. The second reading alone tells that it worked: gh can exit 0 and leave it."""
    aid = json.loads(r["payload"])["attempt"]
    same = lambda c, event: any(x["event"] == event for x in owed(c, aid))
    at = next(iter(owed(c, aid)), None)
    if at is None:
        return f"{aid}: no merge to take back", None
    job, n = get_job(c, at["job"]), at["pr"]
    node = ask(job, n, lambda d: d["id"], "pr", "view", str(n), "--json", "id")
    state, left = look(job, n, node)
    names = " and ".join(ENDS[key][0] for key in left)
    if left:
        if not same(c, at["event"]):
            return f"{aid}: ork called the merge of PR #{n} again meanwhile", None
        said = [pull.first_line(pull.gh(*graphql(node, ENDS[key][1]), repo=job["repo"], check=False)[1]) for key in left]
        state, still = look(job, n, node)
        if still:
            raise Failed(f"PR #{n} still has its {' and '.join(ENDS[key][0] for key in still)}: {'; '.join(said)}")
    found = f"PR #{n} " + (f"is {state.lower()} already" if state != "OPEN" else
                           f"has no {names} any more" if left else "had no merge queue entry and no auto-merge")

    def after(c):
        if not same(c, at["event"]):
            return
        core.event(c, at["job"], aid, DONE, found)
        now = get_attempt(c, aid)["state"]
        if state == "MERGED" and now not in APPROVED:
            post.outbox_add(c, "notify", None, {"reason": f"PR #{n} of {aid} was merged on GitHub, but the attempt is not "
                                                          f"approved ({now}): look at what it brought into the base"})
    return found, after


post.OUTBOX_KINDS[KIND] = take_back


def tell(c, r, detail):
    """post.row_failed's hook for a row that failed for the last time. The person is told once; later rows go on trying
    until due ends them, without a further word."""
    p = json.loads(r["payload"])
    if not p["told"]:
        post.outbox_add(c, "notify", None, {
            "reason": f"PR #{p['pr']} of {p['attempt']}: ork could not take back the merge that it left on GitHub, so GitHub may "
                      "still merge the pull request. ork tries again each hour for seven days; on its page you can take it out of the merge "
                      f"queue and disable its auto-merge. {core.tail(detail, 3)}"})


post.OUTBOX_FAILED[KIND] = tell
