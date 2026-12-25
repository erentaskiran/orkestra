"""Notifications: their text, the calls of notify.cmd, the notes about failed tries and why one waits."""
import json
import os
import re
import signal
import subprocess
import tempfile
import time

from . import listing, post, store
from ..state import core

NOTIFY_S = 60
SHOWN_CHARS, JOINT_CHARS, OUTPUT_CHARS = 300, 3000, 200


def tries(r):
    """What the payload of notify row r says about its tries. `why` is there once notify.cmd failed for it."""
    return json.loads(r["payload"] or "{}").get("tries") or {}


def noted(r, new):
    """The payload of notify row r with new in its tries."""
    return json.dumps(dict(json.loads(r["payload"] or "{}"), tries=dict(tries(r), **new)))


def message(r):
    p = json.loads(r["payload"] or "{}")
    return p.get("text") or p.get("reason", "")


def notify_call(left, failures, broken):
    """The rows of the next call of notify.cmd: all that wait after a failure, else a single one. After a failed joint call
    (broken counts them) the row that was last alone the longest ago goes by itself, so a refused one holds back none. When
    that works, one of the others is refused: they go once more together, without the one refused most often or last."""
    waited = [r for r in left if "why" in tries(r)]
    if broken and waited:
        waited.remove(max(waited, key=lambda r: (tries(r).get("refused", 0), tries(r).get("alone", 0))))
    if len(waited) > 1 and not failures and broken < 2:
        return waited
    return [min(left, key=lambda r: (tries(r).get("alone", 0), r["id"]))]


def notify_text(rows):
    """What one call says: the text of a single row; of more, the oldest first, and in the last line how many are left out."""
    if len(rows) == 1:
        return message(rows[0])
    out, shown = f"{len(rows)} notifications waited while notify.cmd failed:", 0
    for r in sorted(rows, key=lambda r: r["id"]):
        line = f"\n{r['ts']} {message(r)[:SHOWN_CHARS]}"
        if len(out) + len(line) > JOINT_CHARS - 50:
            break
        out, shown = out + line, shown + 1
    return out + (f"\nnot shown: {len(rows) - shown}" if shown < len(rows) else "")


def hide_command(cmd, out):
    """The last line of notify.cmd's output without the command, its lines and its long words: one can be a token."""
    line = core.tail(out, 1)
    words = re.findall(r"[^\s'\"]{16,}", cmd) + re.findall(r"[\w.~:+%@-]{16,}", cmd)
    lines = [x.strip() for x in cmd.splitlines() if len(x.strip()) >= 8]
    for part in sorted({cmd, *words, *lines}, key=len, reverse=True):
        line = line.replace(part, "[command]")
    return store.why_line(line)[:OUTPUT_CHARS]


def notify_run(cmd, text, limit):
    """Run notify.cmd: (why it failed or None, whether it reached limit). Then it is ended with the processes of its session.
    Its output goes to a file, because a child that goes on would hold a pipe open."""
    with tempfile.TemporaryFile() as f:
        try:
            p = subprocess.Popen(["sh", "-c", cmd], stdin=subprocess.DEVNULL, stdout=f, stderr=f, start_new_session=True,
                                 env=dict(os.environ, ORK_NOTIFY_REASON=text))
            rc = p.wait(limit)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()
            return f"notify.cmd was ended at its time limit of {limit} s", True
        except (OSError, ValueError) as e:
            return f"notify.cmd did not start: {type(e).__name__}", False
        f.seek(0)
        return f"notify.cmd exit {rc}; {hide_command(cmd, f.read().decode(errors='replace'))}" if rc else None, False


def outage(c):
    """The line that notifications do not work, while one waits after a failure of notify.cmd, else None."""
    rows = c.execute("SELECT payload FROM outbox WHERE kind='notify' AND state='pending'").fetchall()
    found = [t for t in map(tries, rows) if "why" in t]
    if not found or store.loop_live(store.loop_profile(c), "notify.cmd").strip() in ("", "unset"):
        return None
    since = time.strftime(listing.SHOW_TIME, time.localtime(store.loop_epoch(min(t["since"] for t in found))))
    why = max(found, key=lambda t: t["at"])["why"]
    return f"notifications do not work: {len(found)} waiting since {since}; last failure: {why}"


def notify_counted(c, r, detail, count="dead"):
    """row_failed for a notify row, whose `dead` steps count apart from how often it was `refused`."""
    n = tries(r).get(count, 0) + 1
    c.execute("UPDATE outbox SET payload=? WHERE id=?", (noted(r, {count: n}), r["id"]))
    post.row_failed(c, r, detail, n)


def notify_again(c, last):
    """Notify row last went out: all that wait after a failure are due now, and the failures of an older one count from now on."""
    for r in c.execute("SELECT * FROM outbox WHERE kind='notify' AND state='pending'").fetchall():
        t, at = tries(r), post.clock() if "why" in tries(r) else r["next_at"]
        new = {"refused": t.get("refused", 0)} if r["id"] < last else {}
        c.execute("UPDATE outbox SET payload=?, next_at=? WHERE id=?", (noted(r, new), at, r["id"]))


def notify_failed(c, u, rows, why, tried=True):
    """Note why the notify rows wait. tried: a call with them failed; only a row that was alone in it can be the reason."""
    with core.locked():
        for i in [r["id"] for r in rows]:
            r = c.execute("SELECT * FROM outbox WHERE id=?", (i,)).fetchone()
            new = {"why": why, "at": post.clock(), "since": tries(r).get("since") or post.clock()}
            new.update({"alone": u["seq"]} if tried and len(rows) == 1 else {})
            at = store.loop_ts(store.loop_clock() + post.retry_s("notify", r["attempts"])) if tried else r["next_at"]
            c.execute("UPDATE outbox SET payload=?, next_at=? WHERE id=?", (noted(r, new), at, i))
            if "alone" in new and "refused" in tries(r):
                notify_counted(c, dict(r, payload=noted(r, new)), why, "refused")
        c.commit()
    post._handled(u, [r["id"] for r in rows])


def send_notifications(c, u, rows, cmd):
    """Send the notify rows, call by call (notify_call). Two failures in a row, or one at the time limit, end it."""
    left, failures, broken, why, late, done = list(rows), 0, 0, None, False, []
    while left and failures < 2 and not late:
        call = notify_call(left, failures, broken)
        why, late = notify_run(cmd, notify_text(call), NOTIFY_S)
        done.append(f"notify {', '.join(str(r['id']) for r in call)}" + (f" failed: {why}" if why else ""))
        if why:
            notify_failed(c, u, call, why)
        else:
            post._finish(c, u, call, after=lambda c, last=max(r["id"] for r in call): notify_again(c, last))
        failures = failures + 1 if why else 0
        broken += bool(why) and len(call) > 1
        left = [r for r in left if r not in call or why and len(call) > 1]
    notify_failed(c, u, left, why, tried=False)
    return done
