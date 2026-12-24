"""The owner's answer to the question of a brief round, read from the issue (ork issue). One outbox row stands for the
wait: the post step looks at the issue, and the row makes itself due again until the loop goes on or the look ends. The
stored text of the issue then holds the answer, so every later round has it in REQUEST."""
import json

from . import comment, issue, post, queue, store
from ..forge import issues
from ..state import core
from .control import raise_limits
from .phase import loop_transition


KIND = "answer"
LOOK_S, AGAIN_S, UNREAD_S = 600, 3600, 86400
CLAIM = "Found by ork loop L"


def _round(c, lid):
    """The seq of the newest accepted brief round of loop lid."""
    return c.execute("SELECT MAX(seq) FROM loop_units WHERE loop=? AND role='brief' AND outcome='ok'", (lid,)).fetchone()[0]


def follow(c, loop):
    """What adds the row for the question that loop asks now, once its comment stands (after(c) of the comment row)."""
    seq = _round(c, loop["id"])

    def add(c):
        rid = post.outbox_add(c, KIND, loop["id"], {"round": seq, "seen": post.clock(), "outbox_failed": True})
        due_again(c, rid, LOOK_S)
    return add


def due_again(c, rid, wait, attempts=0, **said):
    """Make row rid due in wait seconds; said changes its payload."""
    payload = json.loads(c.execute("SELECT payload FROM outbox WHERE id=?", (rid,)).fetchone()["payload"])
    c.execute("UPDATE outbox SET state='pending', attempts=?, next_at=?, payload=? WHERE id=?",
              (attempts, store.loop_ts(store.loop_clock() + wait), json.dumps({**payload, **said}), rid))


def _waiting(c, r):
    """(loop, the first line of ork's comment) while the loop still waits for the very question of row r, else None."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (r["loop"],)).fetchone()
    if _round(c, loop["id"]) != json.loads(r["payload"])["round"]:
        return None
    made = comment.TEXTS["question"](c, loop)
    return made and (loop, f"{comment.MARK}{made[0]} -->")


def _ended(repo, run, got, mark):
    """Why no answer can be taken from the issue any more, and what puts it right; None while one can."""
    if got["state"] != "OPEN":
        return "it is closed; reopen it"
    if issues.digest(got["title"], got["body"]) != run["hash"]:
        return "its title or text changed since the work began; undo the edit"
    if not any(comment.by_ork(x, mark, got["author"]) for x in got["comments"]):
        return "ork's question is gone from it"
    edited = issues.editors(repo, issues.present_name(run["number"], got["url"]), run["number"], got["author"])
    if edited:
        return f"its text or a comment of its author was edited by {', '.join(x or 'a deleted account' for x in edited)}"
    return None


def _answered(run, got, mark):
    """Whether the author wrote, below ork's question, something that the stored text does not hold and ork did not write.
    _ended has found the question, so the author is no deleted account."""
    asked = next(i for i, x in enumerate(got["comments"]) if comment.by_ork(x, mark, got["author"]))
    new = [issue.text_of("", [x], got["author"]) for x in got["comments"][asked + 1:] if not x["body"].startswith(CLAIM)]
    return any(f"{x}\n\n" not in f"{run['text']}\n\n" for x in new if x)


def _way(loop):
    return f"Answer with ork loop say L{loop['id']}, then run ork loop resume L{loop['id']}"


def _tell(c, loop, reason, text):
    post.outbox_add(c, "notify", loop["id"], {"loop": loop["id"], "reason": reason,
                                              "text": f"L{loop['id']} {loop['job']} T{loop['n']}: {text}"})


def _resume(c, loop, number, text):
    """The new text of the issue, and the loop goes on as after a plain ork loop resume."""
    c.execute("UPDATE issue_runs SET text=? WHERE job=? AND n=?", (text, loop["job"], loop["n"]))
    raised = raise_limits(c, loop, json.loads(loop["config"]))
    loop = c.execute("SELECT * FROM loops WHERE id=?", (loop["id"],)).fetchone()
    cfg = store.loop_cfg(c, loop)
    new = loop_transition(store.loop_state(c, loop, cfg), "resume", cfg)
    store.loop_apply(c, loop, new)
    core.event(c, loop["job"], f"L{loop['id']}", "resumed",
               "; ".join([f"in {new['phase']} after an answer on issue #{number}", *raised]))


def _read(c, r, loop, mark):
    """Ask GitHub: (detail, act(c, loop)), where act does what was found with the loop row read again."""
    run, repo = issue.run_of(c, loop["job"], loop["n"]), core.get_job(c, loop["job"])["repo"]
    number = run["number"]
    got = issues.read(repo, run["repo"], number)
    why = _ended(repo, run, got, mark)
    if why:
        return f"no more looks at issue #{number}", lambda c, loop: _tell(
            c, loop, "answer-ended", f"ork no longer looks for an answer on issue #{number}: {why}. {_way(loop)}")
    if _answered(run, got, mark):
        text = issue.text_of(got["body"], got["comments"], got["author"])
        return f"answer on issue #{number}", lambda c, loop: _resume(c, loop, number, text)
    return f"no answer on issue #{number}", lambda c, loop: due_again(c, r["id"], LOOK_S, seen=post.clock(), told=False)


def look(c, r):
    """post.step_post's handler of an answer row: (detail, after(c)). after asks again, in the transaction that ends the row,
    whether the loop still waits; a drain leaves the row for later."""
    found = _waiting(c, r)
    if not found:
        return f"L{r['loop']}: no longer waits for an answer", None
    detail, act = ("no look during the drain", None) if queue.draining() else _read(c, r, *found)

    def after(c):
        still = _waiting(c, r)
        if still and (act is None or queue.draining()):
            due_again(c, r["id"], LOOK_S)
        elif still:
            act(c, still[0])
    return f"L{r['loop']}: {detail}", after


post.OUTBOX_KINDS[KIND] = look


def failed(c, r, detail):
    """post.row_failed's hook: one try an hour while the loop waits, and one notification after a day without a read."""
    found, said = _waiting(c, r), json.loads(r["payload"])
    if not found:
        c.execute("UPDATE outbox SET state='done' WHERE id=?", (r["id"],))
        return
    loop, late = found[0], store.loop_clock() >= store.loop_epoch(said["seen"]) + UNREAD_S
    if late and not said.get("told"):
        number = issue.run_of(c, loop["job"], loop["n"])["number"]
        _tell(c, loop, "answer-unread", f"ork could not read issue #{number} since {said['seen']} and tries again every hour: "
                                        f"{core.tail(detail, 3)}. If you do not want to wait: {_way(loop)}")
    due_again(c, r["id"], AGAIN_S, post.MAX_ATTEMPTS - 1, told=late or bool(said.get("told")))


post.OUTBOX_FAILED[KIND] = failed
