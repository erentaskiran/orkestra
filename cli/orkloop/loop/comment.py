"""The comments that ork writes on the issue of a loop (ork issue). Queueing only inserts an outbox row; the post step
makes the text, checks it for private values and asks GitHub. The mark names what the comment is about, so that a second
try finds the first one."""
import getpass
import hashlib
import json
import re
import socket
import unicodedata

from . import answer, issue, post, store
from ..claims import claimflow
from ..forge import issues, pull
from ..round import asked, inputs
from ..state import core
from ..step import briefing, verify


KIND = "comment"
MARK = "<!-- ork:"
ASKS = ("ork has questions about this issue. To its author: please answer them in one comment on this issue; ork reads it "
        "within about ten minutes and goes on:")
MOST_CHARS = 2200
MOST_ASKED_CHARS = 8000
AGAIN_S, GIVE_UP_S = 3600, 86400
MAIL = re.compile(r"[\w.!#$%&'*+/=?^`{|}~-]+@[\w-]+(?:\.[\w-]+)*\.[^\W\d_]{2,}")
UNSEEN = re.compile("[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u3164\ufe00-\ufe0f\uffa0\U000e0100-\U000e01ef]")


def add(c, lid, what):
    """Queue the comment what of loop lid, once, when its task was made from an issue (the caller commits)."""
    loop = c.execute("SELECT job, n FROM loops WHERE id=?", (lid,)).fetchone()
    if not issue.run_of(c, loop["job"], loop["n"]):
        return
    if not c.execute("SELECT 1 FROM outbox WHERE kind=? AND loop=? AND json_extract(payload, '$.what')=?",
                     (KIND, lid, what)).fetchone():
        post.outbox_add(c, KIND, lid, {"what": what, "since": post.clock(), "outbox_failed": True})


def own(body):
    """Whether a comment starts with ork's mark."""
    return body.startswith(MARK)


def by_ork(x, mark, login):
    """Whether x is ork's comment with this very mark: anybody can copy a mark, so only one that login wrote counts, and an
    empty author, a deleted account, is nobody's login."""
    return bool(login) and x["author"] == login and x["body"].startswith(mark)


def _merged(c, loop):
    at = core.get_attempt(c, loop["attempt"])
    if not at["pr"]:
        return None
    accept = c.execute("SELECT accept FROM tasks WHERE job=? AND n=?", (loop["job"], loop["n"])).fetchone()["accept"]
    seen, last = briefing.report(c, loop["id"]), inputs.last_verify(c, loop["id"])
    said = f"ork merged #{at['pr']} for this issue."
    proven = accept and seen and seen["accept"] == accept and last and not last["problems"] and last["head"] == at["head"]
    if proven:
        said += " This acceptance test failed before the change and passes now:"
    return f"merged {at['pr']}", said, accept if proven else ""


def _brief_result(c, loop, reason):
    """The result of the newest accepted brief round while loop is parked in phase brief for reason, else {}; also {}
    when the files of the round are gone."""
    if (loop["phase"], loop["state"], loop["park_reason"]) != ("brief", "parked", reason):
        return {}
    last = c.execute("SELECT dir FROM loop_units WHERE loop=? AND role='brief' AND outcome='ok' ORDER BY seq DESC LIMIT 1",
                     (loop["id"],)).fetchone()
    return verify._structured(last) if last else {}


def _keyed(what, said, words):
    return f"{what} {hashlib.sha256(words.encode()).hexdigest()[:12]}", said, words


def _question(c, loop):
    pairs = asked.pairs(_brief_result(c, loop, "question"))
    if not pairs:
        return None
    return _keyed("question", ASKS, "\n".join(f"{i}. {asked.block(q, entry)}" for i, (q, entry) in enumerate(pairs, 1)))


def _no(c, loop):
    result = _brief_result(c, loop, "not-for-a-loop")
    if not result:
        return None
    return _keyed("no", "ork does not work on this issue and leaves it open. Its reason and evidence:",
                  f"Reason: {result['reason']}\nEvidence: {result['evidence']}")


TEXTS = {"merged": _merged, "question": _question, "no": _no}


def _clean(words):
    """words with \\n as the only line end and without the characters that nobody sees."""
    lines = re.sub("\r\n?|[\x85\u2028\u2029]", "\n", words)
    seen = (x for x in lines if x in "\n\t" or x.isprintable() or unicodedata.category(x) == "Zs")
    return UNSEEN.sub("", "".join(seen))


def _in_files(repo, commit, name):
    """Whether name is a word in the files of commit; False when git cannot answer."""
    return core.sh(["git", "-C", repo, "grep", "-qiwIF", "-e", name, commit, "--"], check=False,
                   limit=pull.GH_LIMIT_S)[0] == 0


def _private(c, loop, words, repo, commit):
    """The kind of the first private value in words, or None. A user or host name that the files of commit hold anyway, or
    that is shorter than 4 characters, is not private."""
    cfg = store.loop_cfg(c, loop)
    if claimflow.redactor(c, loop, cfg, lines=())(words) != words:
        return "a token or a path"
    if claimflow.redactor(c, loop, cfg, lines=claimflow.note_lines(c, loop))(words) != words:
        return "a line of a note to this loop"
    if MAIL.search(words):
        return "a mail address"
    host = socket.gethostname()
    for kind, name in (("the user name", getpass.getuser()), ("the host name", host), ("the host name", host.split(".")[0])):
        if len(name) >= 4 and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", words, re.IGNORECASE) \
                and not _in_files(repo, commit, name):
            return kind
    return None


def _body(key, said, words):
    head = f"{MARK}{key} -->\n{said}"
    if not words.strip():
        return head
    fence = "`" * max([3, *(len(run) + 1 for run in re.findall("`+", words))])
    most = MOST_ASKED_CHARS if key.startswith("question ") else MOST_CHARS
    if len(words) > most:
        words = f"{words[:most]}\n[cut after {most} characters]"
    return f"{head}\n\n{fence}\n{words}\n{fence}"


def write(c, r):
    """post.step_post's handler of a comment row: (detail, after(c))."""
    loop = c.execute("SELECT * FROM loops WHERE id=?", (r["loop"],)).fetchone()
    number, name = (issue.run_of(c, loop["job"], loop["n"])[k] for k in ("number", "repo"))
    repo = core.get_job(c, loop["job"])["repo"]
    what = json.loads(r["payload"])["what"]
    then = answer.follow(c, loop) if what == "question" else None
    made = TEXTS[what](c, loop)
    if made is None:
        return f"L{loop['id']}: no comment to write on issue #{number}", None
    key, said, words = made
    words, mark = _clean(words), f"{MARK}{key} -->"
    sent = json.loads(r["payload"]).get("sent")
    sender = sent[1] if sent and sent[0] == mark else None
    there = f"L{loop['id']}: issue #{number} has the comment already", then
    at = core.get_attempt(c, loop["attempt"])
    found = words and _private(c, loop, words, repo, at["head"] or at["base_sha"])
    if sender or not found:
        login, got = issues.login(repo), issues.read(repo, name, number)
        if any(by_ork(x, mark, sender) for x in got["comments"]):
            return there
    if found:
        text = (f"L{loop['id']} {loop['job']} T{loop['n']}: ork wrote no comment on issue #{number}, because its text "
                f"would hold {found}")
        return f"L{loop['id']}: comment held back", lambda c: post.outbox_add(
            c, "notify", loop["id"], {"loop": loop["id"], "reason": "comment-private", "text": text})
    if got["author"] != login:
        other = (f"L{loop['id']} {loop['job']} T{loop['n']}: ork wrote no comment on issue #{number} of {name}, because its "
                 f"author is {got['author'] or 'a deleted account'} and gh works as {login}")
        return f"L{loop['id']}: issue #{number} is not of the login of gh", lambda c: post.outbox_add(
            c, "notify", loop["id"], {"loop": loop["id"], "reason": "comment-other-issue", "text": other})
    if any(by_ork(x, mark, login) for x in got["comments"]):
        return there
    with core.locked():
        c.execute("UPDATE outbox SET payload=json_set(payload, '$.sent', json_array(?, ?)) WHERE id=?",
                  (mark, login, r["id"]))
        c.commit()
    code, out = pull.gh("issue", "comment", str(number), "--repo", f"github.com/{name}", "--body", _body(key, said, words),
                        repo=repo, check=False)
    if code:
        raise core.Failed(f"issue #{number} took no comment: {pull.first_line(out)}")
    return f"L{loop['id']}: comment on issue #{number}", then


post.OUTBOX_KINDS[KIND] = write


def failed(c, r, detail):
    """post.row_failed's hook: one try an hour until the row is a day old, then one notification."""
    now, said = store.loop_clock(), json.loads(r["payload"])
    if now < store.loop_epoch(said["since"]) + GIVE_UP_S:
        c.execute("UPDATE outbox SET state='pending', next_at=? WHERE id=?", (store.loop_ts(now + AGAIN_S), r["id"]))
        return
    loop = c.execute("SELECT * FROM loops WHERE id=?", (r["loop"],)).fetchone()
    number = issue.run_of(c, loop["job"], loop["n"])["number"]
    if not said.get("sent"):
        text = f"ork could not write its comment on issue #{number} within a day and stops trying"
    else:
        text = (f"the comment of ork may be on issue #{number}, but ork could not confirm it within a day and stops "
                "trying")
        if said["what"] == "question":
            text += f". ork does not read an answer there. {answer.way(loop)}"
    post.outbox_add(c, "notify", loop["id"], {
        "loop": loop["id"], "reason": "comment-failed",
        "text": f"L{loop['id']} {loop['job']} T{loop['n']}: {text}: {core.tail(detail, 3)}"})


post.OUTBOX_FAILED[KIND] = failed
