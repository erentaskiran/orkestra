"""ork issue --new: opens an issue with a text on stdin and takes it into the loop queue as ork issue <n> does."""
import json
import sys

from . import issue, snapshot, store
from ..forge import issues
from ..state import core, schema
from ..state.core import Refused, Usage


LONGEST_TITLE = 200
SAME_FOR_S = 600


def parts(text):
    """(title, body) of the text: the first line and the rest without the empty lines around it; one line alone is both."""
    if not text.strip():
        raise Usage("the text on stdin is empty")
    if "\0" in text:
        raise Usage("the text on stdin holds a NUL byte")
    title, _, body = text.partition("\n")
    title = title.removesuffix("\r")
    if not title.strip():
        raise Usage("the first line is the title and must not be empty")
    while body.startswith(("\n", "\r\n")):
        body = body.partition("\n")[2]
    while body.endswith("\n"):
        body = body[:-1].removesuffix("\r")
    if body.strip():
        return title, body
    if len(title) > LONGEST_TITLE:
        raise Usage(f"the title has {len(title)} characters, over {LONGEST_TITLE}; give a shorter first line and the rest below it")
    return title, title


def _read():
    try:
        return sys.stdin.buffer.read().decode("utf-8")
    except UnicodeDecodeError:
        raise Usage("the text on stdin is not UTF-8") from None


def cmd(job_id, dry_run):
    title, body = parts(_read())
    c = schema.db()
    job_id = job_id or issue._job_here(c)
    job, name = issue._takes_issues(c, job_id)
    if snapshot.would_hide(c, title, body):
        raise Refused("the text holds something secret, such as a token; take it out and send the text again")
    if dry_run:
        print(json.dumps({"repo": name, "public": issues.public(job["repo"], name), "title": title, "body": body}))
        return
    number, url, again = _opened(c, job["repo"], name, title, body)
    said = f"issue #{number} was opened already from this text: {url}" if again else f"issue #{number} is open: {url}"
    try:
        line, others = issue.start(c, job_id, number)
    except BaseException:
        print(f"{said}\ngo on with it: ork issue {number} --job={job_id}", file=sys.stderr)
        raise
    print(said)
    issue.report(line, others)


def _opened(c, repo, name, title, body):
    """(number, address, whether it was there already) of the issue of this text in name. One call at a time for a repository
    looks and opens, so that two with the same text open one."""
    digest = issues.digest(title, body)
    with core.locked(f"issue-new:{name}"):
        old = c.execute("SELECT number, url FROM issue_new WHERE repo=? AND hash=? AND opened>=?",
                        (name, digest, store.loop_clock() - SAME_FOR_S)).fetchone()
        if old:
            return old["number"], old["url"], True
        issues.login(repo)
        number, url = issues.create(repo, name, title, body)
        with core.locked(), c:
            now = store.loop_clock()
            c.execute("DELETE FROM issue_new WHERE opened<?", (now - SAME_FOR_S,))
            c.execute("INSERT OR REPLACE INTO issue_new(repo, hash, number, url, opened) VALUES(?,?,?,?,?)",
                      (name, digest, number, url, now))
    return number, url, False
