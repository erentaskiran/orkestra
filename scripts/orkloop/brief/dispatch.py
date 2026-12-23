"""Ork dispatch: the text a worker starts with."""
import os

from ..state import core, schema
from ..attempt.review import review_round
from ..attempt.prepare import setup_cmd
from ..state.briefs import brief_file, brief_hash, brief_key
from ..state.core import Refused, SKILL_DIR, Usage, check_passed, get_attempt, get_job, now


def rules_line():
    return (f"Read {os.path.join(SKILL_DIR, 'references', 'worker-rules.md')} completely before anything else. "
            "It is binding. A report that breaks it is rejected unread. A claim without a source is not accepted.")


def cmd_dispatch(a):
    """Print the dispatch for an attempt's worker, built from the database, and record it.
    Start the worker with exactly this text. implement: needs a passed brief-check of the
    stored brief. review: the attempt must be verified; the round and the DIFF come from ork."""
    with core.locked():
        c = schema.db()
        at = get_attempt(c, a.id)
        job = get_job(c, at["job"])
        t = c.execute("SELECT * FROM tasks WHERE job=? AND n=?", (at["job"], at["n"])).fetchone()
        if t["state"] == "proposed":
            raise Refused(f"T{at['n']} is proposed; a proposed task is not dispatched until it is approved")
        text = t["brief_text"]
        if not text:
            raise Refused(f"T{at['n']} has no stored brief (ork task-add --brief)")
        h = brief_hash(text)
        path = brief_file(at["job"], at["n"], text)
        if a.role == "implement":
            if at["state"] != "live":
                raise Refused(f"{a.id} is {at['state']}; an implement worker starts on a live attempt")
            if not check_passed(c, at["job"], at["n"], "brief", brief_key(text, t["accept"])):
                raise Refused(f"the stored brief of T{at['n']} (hash {h}) has not passed a brief-check with its "
                              f"current ACCEPT: ork brief-check {at['job']} {at['n']}")
            lines = [rules_line(), f"Then read {path} completely. It is your task.",
                     f"REPO: {at['wt']}. Your shell may start elsewhere: run every command as `cd {at['wt']} && "
                     "<command>`, and never read or write outside REPO except the brief file.",
                     f"SETUP: {setup_cmd(job) or 'none'}",
                     f"COMMIT: yes, on your current branch, message \"{t['title']}\". No Co-Authored-By line and "
                     "no AI or tool attribution."]
            if a.previous_failure:
                lines += ["PREVIOUS ATTEMPT FAILED:", open(a.previous_failure).read().rstrip(),
                          "Fix this. Everything else in the brief still holds."]
            rnd, head = None, at["head"]
        else:
            if at["state"] != "verified":
                raise Refused(f"{a.id} is {at['state']}; a reviewer starts on a verified attempt (ork verify)")
            rnd, prev = review_round(c, at)
            if rnd > 2:
                raise Refused("round limit: this attempt already had 2 review rounds")
            head = at["head"]
            if rnd == 2 and prev and prev["head"]:
                diff = f"git diff {prev['head']} {head}   (the fix only)"
            else:
                diff = f"git diff {at['base_sha']} {head}"
            lines = [rules_line(), "ROLE: review",
                     f"REPO: {at['wt']}. Run every command as `cd {at['wt']} && <command>`. Do not edit, commit or "
                     "leave files behind.",
                     f"DIFF: {diff}",
                     f"ORIGINAL BRIEF: read {path} completely. Its ROLE line is the implementer's; your ROLE is "
                     "review. Its DECISIONS are binding on the change: a change that breaks one is a critical issue.",
                     f"ROUND: {rnd}"]
            if rnd == 2:
                if not a.previous_blockers:
                    raise Usage("round 2 needs --previous-blockers <file> with the round-1 blocking findings, verbatim")
                lines += ["PREVIOUS BLOCKERS (check each: fixed | not fixed, with proof):",
                          open(a.previous_blockers).read().rstrip()]
        out = "\n".join(lines) + "\n"
        c.execute("INSERT INTO dispatches(attempt, role, round, head, hash, path, ts) VALUES(?,?,?,?,?,?,?)",
                  (a.id, a.role, rnd, head, h, path, now()))
        core.event(c, at["job"], a.id, "dispatch", f"{a.role}" + (f" r{rnd}" if rnd else "") + f" brief {h}")
        c.commit()
    print(out, end="")


def args_dispatch(s):
    x = s.add_parser("dispatch", help="print and record the exact text a worker starts with")
    x.add_argument("id"); x.add_argument("--role", choices=["implement", "review"], default="implement")
    x.add_argument("--previous-failure", help="file: the failed command and its output (implement retry)")
    x.add_argument("--previous-blockers", help="file: the round-1 blocking findings, verbatim (review round 2)")
    x.set_defaults(f=cmd_dispatch)
