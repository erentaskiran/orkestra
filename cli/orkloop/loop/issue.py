"""The stored text of the GitHub issue a task was made from."""
import json
import os
import re
import sqlite3
import sys

from ..state import core, schema
from ..state.core import Refused, Usage


TRIAL = "a trial for small bugs: take an open GitHub issue of your own login into the loop queue without a brief"
SETTINGS = {"loop.acceptance": "on", "loop.tdd": "off", "loop.max_total_rounds": "18"}


class JobRefused(Refused):
    """The job cannot take any issue as it is. why is the reason without the issue and the task that met it."""
    def __init__(self, text, why=None):
        super().__init__(text)
        self.why = why or text


class ClaimedElsewhere(Refused):
    """Another ork has the claim of the issue."""


def settings(c, job):
    """The settings of a new task of the job: SETTINGS, with loop.max_total_rounds of the job or profile when that is higher,
    because the setting of a task wins."""
    from ..state.config import loop_config
    key = "loop.max_total_rounds"
    return {**SETTINGS, key: max(SETTINGS[key], loop_config(c, job, 0)[key][0], key=int)}


def run_of(c, job, n):
    """The issue_runs row of the task, or None."""
    return c.execute("SELECT * FROM issue_runs WHERE job=? AND n=?", (job, n)).fetchone()


def args_issue(s):
    x = s.add_parser("issue", help=TRIAL, description=f"ork issue <n> is {TRIAL}. ork issue show <n> prints what became of it. "
                     "ork issue take <n> moves the claim of the issue from another ork to this one. ork issue watch <job> on|off "
                     "takes new issues by itself, or ends that; ork issue watch shows what is on. ork issue --new opens an issue with "
                     "the text on stdin and takes it.")
    x.add_argument("what", nargs="?", help="the number of the issue, or show, take or watch")
    x.add_argument("number", nargs="?", help="the number of the issue after show or take, the job after watch")
    x.add_argument("switch", nargs="?", help="on or off after watch <job>")
    x.add_argument("--job", help="default: the job in state next or open of the current folder's repository")
    x.add_argument("--new", action="store_true", help="open an issue with the text on stdin, the first line as title, and take it")
    x.add_argument("--dry-run", action="store_true", help="with --new: open nothing, print as JSON what would go out")
    x.set_defaults(f=cmd_issue)


def cmd_issue(a):
    new, dry_run = getattr(a, "new", False), getattr(a, "dry_run", False)
    if (dry_run and not new) or (new and a.what is not None):
        raise Usage("expected ork issue --new [--dry-run] without a number or another word; --dry-run goes only with --new")
    if new:
        from . import issue_new
        issue_new.cmd(a.job, dry_run)
        return
    if a.what == "watch" and not a.job:
        from . import issue_watch
        issue_watch.cmd(a.number, a.switch)
        return
    act = {"show": _show, "take": _take}.get(a.what)
    given = a.number if act else a.what
    m = re.fullmatch(r"#?([1-9][0-9]{0,17})", given or "")
    if not m or (a.number and not act) or getattr(a, "switch", None):
        raise Usage("expected ork issue <n>, ork issue show <n> or ork issue take <n>, with the number of one issue, or ork issue "
                    "watch, or ork issue watch <job> on|off without --job")
    (act or _start)(a.job, int(m.group(1)))


def _slug(repo):
    """forge.issues.slug, None for a job without a repository. The modules that lead back to this one are imported at the
    call: attempt/gate, which they all load, takes run_of from here."""
    from ..forge import issues
    return issues.slug(repo) if repo else None


def _job_here(c):
    """The id of the one job in state next or open whose repository is that of the current folder."""
    from ..plan import spec
    here = spec.repo_key(os.getcwd())
    found = [j["id"] for j in c.execute("SELECT id, repo FROM jobs WHERE state IN ('next', 'open') ORDER BY id").fetchall()
             if spec.repo_key(j["repo"]) == here]
    if len(found) == 1:
        return found[0]
    if found:
        raise Usage(f"the jobs {', '.join(found)} have the repository of this folder; choose one with --job")
    raise Usage("no job in state next or open has the repository of this folder; name the job with --job")


def _takes_issues(c, job_id):
    """(job row, owner/name on GitHub) of a job that can work on an issue; else JobRefused."""
    from ..state.config import loop_config
    job = core.get_job(c, job_id)
    if job["state"] not in ("next", "open"):
        way = f"run ork plan-move {job_id} next" if job["state"] == "draft" else "choose another job with --job"
        raise JobRefused(f"job {job_id} is {job['state']}, not next or open; {way}")
    if job["landing"] != "pr":
        raise JobRefused(f"job {job_id} lands with {job['landing']}, and ork issue needs GitHub pull requests; run ork plan-set "
                         f"{job_id} --landing pr, or choose another job with --job")
    name = _slug(job["repo"])
    if not name:
        raise JobRefused(f"the origin of job {job_id} is not on github.com; choose another job with --job")
    if loop_config(c, job_id, 0)["loop.suite_junit_cmd"][0] not in ("", "unset"):
        raise JobRefused(f"job {job_id} has loop.suite_junit_cmd, which ork issue does not support; choose another job with "
                         "--job, or write a brief for the issue")
    return job, name


def _refuse_taken(c, names, number):
    """Refused while something works on the issue in any job of a GitHub repository in names: a live loop or an open attempt of
    a task made from it or named after it, or such a task of a person that is neither merged nor cancelled."""
    from ..plan import tasks
    rows = c.execute("SELECT t.job, t.n, t.state, j.repo AS checkout, r.repo FROM tasks t JOIN jobs j ON j.id=t.job"
                     " LEFT JOIN issue_runs r ON r.job=t.job AND r.n=t.n"
                     " WHERE r.number=? OR (r.number IS NULL AND (t.title LIKE ? OR t.title LIKE ?)) ORDER BY t.rowid",
                     (number, f"#{number}:%", f"%(part of #{number})%")).fetchall()
    for t in rows:
        if (t["repo"] or _slug(t["checkout"])) not in names:
            continue
        task, work = f"{t['job']} T{t['n']}", tasks.live_work(c, t["job"], t["n"])
        if work:
            end = f"ork attempt-set {work} --state failed" if "/" in work else f"ork loop cancel {work}"
            raise Refused(f"issue #{number} is taken by {work} ({task}); wait until it has ended, or end it with {end}")
        if not t["repo"] and t["state"] != "cancelled" and not core.task_merged(c, t["job"], t["n"]):
            raise Refused(f"issue #{number} is taken by {task}, which is {t['state']}; finish that task, or drop it with ork "
                          f"task-set {t['job']} {t['n']} cancelled")


def _refuse_solved(c, names, number, text, digest):
    """Refused when a task that ork issue made from exactly this title and text is merged."""
    for r in c.execute("SELECT job, n, repo FROM issue_runs WHERE number=? AND hash=? AND text=?",
                       (number, digest, text)).fetchall():
        if r["repo"] in names and core.task_merged(c, r["job"], r["n"]):
            raise Refused(f"issue #{number} is solved: {r['job']} T{r['n']} was made from the same text and is merged; write in "
                          "the issue what is still wrong and start again, or close the issue")


def text_of(body, comments, author):
    """The text that ork stores: body, then the comments of author that do not carry ork's mark, each below its date."""
    from . import comment
    return "\n\n".join([body, *(f"Comment of {x['created']}:\n{x['body']}" for x in comments
                                if x["author"] == author and not comment.own(x["body"]))])


def _from_github(repo, name, number):
    """(issue, its text, how many comments of other people are left out) of an open issue of gh's login that nobody else
    edited and no open pull request closes; else Refused. The text is that of text_of. Who edited is asked after the text is
    read, so that an edit between the two is seen."""
    from ..forge import issues
    me = issues.login(repo)
    try:
        got = issues.read(repo, name, number)
    except Refused as e:
        raise Refused(f"{e}; give the number of an issue") from None
    got["name"] = issues.present_name(number, got["url"])
    if got["author"] != me:
        raise Refused(f"issue #{number} was written by {got['author'] or 'a deleted account'}, and gh works as {me}: ork takes only "
                      "issues of its own login for now; open an issue of your own for it")
    if got["state"] != "OPEN":
        raise Refused(f"issue #{number} is closed; reopen it and start again")
    edited = issues.editors(repo, got["name"], number, me)
    if edited:
        raise Refused(f"issue #{number} was edited by {', '.join(x or 'a deleted account' for x in edited)}, and gh works as {me}: "
                      "ork takes only text that nobody else edited; open an issue of your own for it")
    closing = issues.closers(repo, got["name"], number)
    if closing:
        raise Refused(f"the open pull request {', '.join(f'#{x}' for x in closing)} closes issue #{number}; merge or close it first")
    return got, text_of(got["body"], got["comments"], me), sum(x["author"] != me for x in got["comments"])


def _refuse_unfit(c, job_id, n, lid, cfg, number):
    """Refused when the REQUEST of the new task fills over half of the prompt, or the task may not enter the queue."""
    from . import queue
    from ..round import launch, prompt
    task = c.execute("SELECT * FROM tasks WHERE job=? AND n=?", (job_id, n)).fetchone()
    size, budget = prompt.loop_tokens(launch.request(c, lid, "contract", task)), int(cfg["loop.context_budget"][0])
    if size > budget / 2:
        raise Refused(f"the text of issue #{number} is about {size} tokens, over half of loop.context_budget {budget}; shorten the "
                      "issue, or write a brief for a part of it")
    try:
        queue.entry_gate(c, job_id, n, {})
    except Refused as e:
        way = f"put this right in job {job_id} (ork plan-set {job_id} --suite <cmd> sets the SUITE)"
        raise JobRefused(f"issue #{number}: {e}\n{way} and start again", f"{str(e).partition(chr(10))[2]}\n{way}") from None


def loop_at_work(c, names, number):
    """The id of a loop of this state that works on the issue, made by ork issue in a GitHub repository in names, else None.
    A parked or paused loop still works on it."""
    rows = c.execute("SELECT l.id, r.repo, j.repo AS checkout FROM issue_runs r JOIN loops l ON l.job=r.job AND l.n=r.n"
                     " JOIN jobs j ON j.id=r.job WHERE r.number=? AND l.state NOT IN ('done', 'cancelled') ORDER BY l.id",
                     (number,)).fetchall()
    return next((r["id"] for r in rows if (names - {None}) & {r["repo"], _slug(r["checkout"])}), None)


def _give_back(c, repo, names, number):
    """Free the claim of a start that wrote nothing. What goes wrong here is only said, so that the start ends with its own
    reason."""
    from ..forge import issue_claim
    try:
        if loop_at_work(c, names, number) is None:
            issue_claim.free(repo, number)
    except (core.Failed, sqlite3.Error, OSError) as e:
        print(f"the claim of issue #{number} stays at origin: {e}. {issue_claim.own_way_out(repo, number)}", file=sys.stderr)


def _start(job_id, number):
    c = schema.db()
    report(*start(c, job_id or _job_here(c), number))


def report(line, others):
    """What a start by hand prints: the loop, then how many comments of other people are left out."""
    print(line, flush=True)
    if others:
        print(f"{others} comment{'s' if others > 1 else ''} of other people left out")


def start(c, job_id, number, may=lambda c: None):
    """Take the issue into the queue of the job: (the line that names its task and loop, how many comments of other people are
    left out). It prints nothing on stdout, which is the verdict of a post step. Everything is looked at before GitHub is asked
    and again under the state lock, which no gh call and no push may hold up. The claim comes between the two. may(c) is called
    under that lock before the first write, and what it raises ends the start."""
    from ..forge import issue_claim
    job, name = _takes_issues(c, job_id)
    _refuse_taken(c, {name}, number)
    got, text, others = _from_github(job["repo"], name, number)
    with issue_claim.lock():
        taken = issue_claim.foreign(job["repo"], number)
        if taken:
            raise ClaimedElsewhere(taken)
        try:
            line = _write_rows(c, job_id, name, got, text, number, may)
        except BaseException:
            _give_back(c, job["repo"], {name, got["name"]}, number)
            raise
    return line, others


def _write_rows(c, job_id, name, got, text, number, may):
    """The task, its text and its queued loop in one transaction: the line that names them."""
    from . import queue
    from ..forge import issues
    from ..plan import spec
    names = {name, got["name"]}
    title, digest = spec.one_line(f"#{number}: {got['title']}"), issues.digest(got["title"], got["body"])
    with core.locked(), c:
        may(c)
        if _takes_issues(c, job_id)[1] != name:
            raise JobRefused(f"the origin of job {job_id} is no longer {name}; start again")
        _refuse_taken(c, names, number)
        _refuse_solved(c, names, number, text, digest)
        n = c.execute("SELECT COALESCE(MAX(n), 0) + 1 FROM tasks WHERE job=?", (job_id,)).fetchone()[0]
        c.execute("INSERT INTO tasks(job, n, title, role, model, after, accept, brief, state, uses, brief_text, loop_config)"
                  " VALUES(?,?,?,'implement','sonnet','','',NULL,'queued','',NULL,?)", (job_id, n, title, json.dumps(settings(c, job_id))))
        c.execute("INSERT INTO issue_runs(job, n, repo, number, text, hash, created) VALUES(?,?,?,?,?,?,?)",
                  (job_id, n, got["name"], number, text, digest, core.now()))
        core.event(c, job_id, f"T{n}", "task", title)
        lid, cfg = queue.loop_create(c, job_id, n, {}, "queued")
        c.execute("INSERT INTO loop_queue(job, n, prio, ts) VALUES(?,?,0,?)", (job_id, n, core.now()))
        core.event(c, job_id, f"L{lid}", "loop-enqueued", f"T{n} prio 0")
        _refuse_unfit(c, job_id, n, lid, cfg, number)
    return f"L{lid} {job_id} T{n} {title}"


def _take(job_id, number):
    """Move the claim of the issue from another ork to this one. The open pull requests are asked for after that, so that one
    which the other ork opened just before is named too."""
    from ..forge import issue_claim, issues
    c = schema.db()
    job, name = _takes_issues(c, job_id or _job_here(c))
    with issue_claim.lock():
        old = issue_claim.holder(job["repo"], number)
        if not old:
            print(f"issue #{number}: claimed by nobody; run ork issue {number}")
            return
        if old == issue_claim.own(job["repo"]):
            print(f"issue #{number}: claimed by this ork already")
            return
        now = issue_claim.take(job["repo"], number, old)
        if now:
            raise Refused(f"the claim of issue #{number} changed meanwhile from {old[:12]} to {now[:12]}; run it again")
    print(f"issue #{number}: this ork has the claim now; before, another ork had it (claim {old[:12]})\n"
          "a push or merge that the other ork had begun can still arrive", flush=True)
    for pr in issues.closers(job["repo"], name, number):
        print(f"open pull request that closes it: #{pr}")


def _show(job_id, number):
    """The runs of the issue in the GitHub repository of the job, else of the current folder, whatever the state of the job. A
    run also counts when the origin of its job names that repository, which may be the name from before a rename."""
    c = schema.db()
    name = _slug(core.get_job(c, job_id)["repo"] if job_id else os.getcwd())
    if not name:
        raise Usage(f"the origin of {f'job {job_id}' if job_id else 'this folder'} is not on github.com; name the job with --job")
    rows = c.execute("SELECT r.job, r.n, r.repo, j.repo AS checkout, r.text, l.id, l.phase, l.state, l.park_reason, a.pr"
                     " FROM issue_runs r JOIN jobs j ON j.id=r.job"
                     " JOIN loops l ON l.id=(SELECT MAX(id) FROM loops WHERE job=r.job AND n=r.n)"
                     " LEFT JOIN attempts a ON a.id=l.attempt WHERE r.number=? ORDER BY r.rowid", (number,)).fetchall()
    rows = [r for r in rows if r["repo"] == name or _slug(r["checkout"]) == name]
    if not rows:
        raise Usage(f"ork issue made no task from issue #{number} of {name}")
    for r in rows:
        park = f" ({r['park_reason']})" if r["state"] == "parked" else ""
        print(f"L{r['id']} {r['job']} T{r['n']} | phase {r['phase']} | {r['state']}{park} | "
              + (f"PR #{r['pr']}" if r["pr"] else "no PR"))
    print(f"\n{rows[-1]['text']}")
