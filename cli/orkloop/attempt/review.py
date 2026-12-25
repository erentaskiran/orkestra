"""Ork review: the rounds of a hand review and their limit."""
from ..state import core, schema
from .states import move
from ..state.core import Refused, Usage, get_attempt, now


def review_round(c, at):
    """(round number the next review of this attempt gets, the previous review row or None).
    Rounds count from the last pass: a pass on an older head (work committed after an
    approval) needs a new review of the new head, and that starts again at round 1."""
    rows = c.execute("SELECT * FROM reviews WHERE attempt=? ORDER BY rowid", (at["id"],)).fetchall()
    since = []
    for r in rows:
        since = [] if r["verdict"] in ("pass", "skipped") else since + [r]
    return len(since) + 1, (rows[-1] if rows else None)


def cmd_review(a):
    with core.locked():
        c = schema.db()
        at = get_attempt(c, a.id)
        expected, _ = review_round(c, at)
        if expected > 2 and not a.dangerously_skip_review:
            raise Refused("round limit: this attempt already had 2 review rounds. "
                          "Cowork: ask the user (merge + follow-up / fix yourself / drop). Night: park it.")
        if at["state"] != "verified":
            raise Refused(f"{a.id} is {at['state']}; run ork verify first (after any fix)")
        if a.dangerously_skip_review:
            if not (a.reason or "").strip():
                raise Usage("--dangerously-skip-review needs --reason '<why no reviewer>'")
            c.execute("INSERT INTO reviews(attempt, round, verdict, blockers, followups, dismissed, thread, ts, head)"
                      " VALUES(?,?,?,?,?,?,?,?,?)", (a.id, 0, "skipped", 0, 0, 0, a.reason, now(), at["head"]))
            core.event(c, at["job"], a.id, "review-skipped", a.reason)
            move(c, at, "approved", f"REVIEW SKIPPED: {a.reason}")
            c.commit()
            print("APPROVED WITHOUT REVIEW (logged; the closing card lists it): land it (ork land)")
            return
        if not a.verdict:
            raise Usage("--verdict pass|block (or --dangerously-skip-review --reason)")
        if a.round and a.round != expected:
            raise Usage(f"next round is {expected}, not {a.round}")
        if at["collapsed"] is not None and not c.execute(
                "SELECT 1 FROM dispatches WHERE attempt=? AND role='review' AND round=? AND head=?",
                (a.id, expected, at["head"])).fetchone():
            raise Refused(f"no review worker was dispatched for {a.id} round {expected} at head {at['head'][:12]}: "
                          f"ork dispatch {a.id} --role review prints its dispatch; start the reviewer with it "
                          "(or, only when the user agreed, --dangerously-skip-review --reason '<why>')")
        c.execute("INSERT INTO reviews(attempt, round, verdict, blockers, followups, dismissed, thread, ts, head)"
                  " VALUES(?,?,?,?,?,?,?,?,?)",
                  (a.id, expected, a.verdict, a.blockers, a.followups, a.dismissed, a.thread, now(), at["head"]))
        detail = f"r{expected} {a.verdict}: {a.blockers} blockers, {a.followups} follow-ups, {a.dismissed} dismissed"
        if a.verdict == "pass":
            move(c, at, "approved", detail)
            msg = "APPROVED: land it (ork land)"
        elif expected == 1:
            move(c, at, "review_block", detail)
            msg = "BLOCKED r1: fix once (small fix in the worktree, or a new attempt), ork verify, then round 2"
        else:
            move(c, at, "kept", detail + " | parked after round 2")
            c.execute("UPDATE tasks SET state='parked' WHERE job=? AND n=?", (at["job"], at["n"]))
            msg = "BLOCKED r2: no round 3. Parked; ask the user"
        c.commit()
    print(msg)


def args_review(s):
    x = s.add_parser("review", help="record a review round (max 2); needs a review dispatch at this head")
    x.add_argument("id"); x.add_argument("--round", type=int, help="optional; ork knows the round")
    x.add_argument("--verdict", choices=["pass", "block"])
    x.add_argument("--blockers", type=int, default=0); x.add_argument("--followups", type=int, default=0)
    x.add_argument("--dismissed", type=int, default=0); x.add_argument("--thread")
    x.add_argument("--dangerously-skip-review", action="store_true",
                   help="approve with no reviewer; logged and listed in status and the closing card")
    x.add_argument("--reason", help="why no reviewer (needed with --dangerously-skip-review)")
    x.set_defaults(f=cmd_review)
