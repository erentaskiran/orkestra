"""Takes new issues into the loop queue by itself while a job watches its repository (ork issue watch <job> on|off).

One outbox row for each `on` is the switch and the clock. Its payload says whether it is on, since when, and what the
looks remember; the state of the row does not, because the end of a post step sets it."""
import json
import time

from . import answer, issue, listing, post, queue, store
from ..forge import issues
from ..state import core, integrity, schema
from ..state.core import Refused, Usage


KIND = "issue-watch"
TAKE, FOUND = "ork", "ork-found"
LOOK_S, AGAIN_S, DAY_S, STUCK_S = 600, 3600, 86400, 3600
PLACES, MOST, FAILS = 2, 5, 6
NO_PLACE = ("question", "not-for-a-loop")


class _Over(Exception):
    """This look starts nothing more."""


def cmd(job_id, switch):
    if switch not in (None, "on", "off") or bool(job_id) != bool(switch):
        raise Usage("expected ork issue watch, or ork issue watch <job> on|off")
    {None: _list, "on": _turn_on, "off": _turn_off}[switch](*([job_id] if job_id else []))


def _payload(c, rid):
    return json.loads(c.execute("SELECT payload FROM outbox WHERE id=?", (rid,)).fetchone()["payload"])


def _save(c, rid, **said):
    c.execute("UPDATE outbox SET payload=? WHERE id=?", (json.dumps({**_payload(c, rid), **said}), rid))


def _watching(c):
    """(row id, payload) of each job that is watched now."""
    return [(r["id"], json.loads(r["payload"])) for r in c.execute(
        "SELECT id, payload FROM outbox WHERE kind=? AND json_extract(payload, '$.on') ORDER BY id", (KIND,)).fetchall()]


def _names(c, said):
    """The names on GitHub of the repository that is watched: that of the job's origin, and those that earlier looks met."""
    job = c.execute("SELECT repo FROM jobs WHERE id=?", (said["job"],)).fetchone()
    return {issue._slug(job["repo"]) if job else None, *said["names"]} - {None}


def _runs(c, names):
    """The runs of ork issue in the repository with one of names, each with its loop. The stored name of a run and the
    origin of its job may be from before a rename or after it."""
    rows = c.execute("SELECT r.number, r.repo, r.job, r.n, j.repo AS checkout, l.id, l.state, l.park_reason FROM issue_runs r"
                     " LEFT JOIN jobs j ON j.id=r.job LEFT JOIN loops l ON l.job=r.job AND l.n=r.n ORDER BY l.id").fetchall()
    origin = {path: issue._slug(path) for path in {r["checkout"] for r in rows}}
    return [r for r in rows if {r["repo"], origin[r["checkout"]]} & names]


def _placed(c, names):
    """The runs that have one of the PLACES. ork has asked or answered on the issue of the others, so nothing here waits."""
    return [r for r in _runs(c, names) if r["id"] and r["state"] not in ("done", "cancelled")
            and not (r["state"] == "parked" and r["park_reason"] in NO_PLACE)]


def _no_budget(c):
    unset = store.loop_live(store.loop_profile(c), "budget.daily_usd").strip().lower() in ("", "unset")
    return "budget.daily_usd is not set, and watching spends money with nobody there; set it with ork config-set " \
           "budget.daily_usd <dollars>" if unset else None


def _unfit(c, job_id):
    """What a person has to put right before the job can take issues, by topic."""
    out = {"budget": _no_budget(c)}
    try:
        issue._takes_issues(c, job_id)
    except issue.JobRefused as e:
        out["job"] = str(e)
    return {topic: why for topic, why in out.items() if why}


def _closed(c):
    """What keeps ork from taking any issue whatever has the places, else None."""
    if queue.draining():
        return "the queue is drained"
    return "the budget of the day is spent" if listing.budget_today(c)["hit"] else None


def _have_places(held):
    return ", ".join(f"L{r['id']}" for r in held) + " have the places"


def _full(c, names):
    """What will pass by itself or with the end of a run, and keeps ork from asking GitHub until then; else None."""
    held = _placed(c, names)
    return _closed(c) or (_have_places(held) if len(held) >= PLACES else None)


def _may_watch(c, job_id, names):
    """(job row, owner/name) of a job that can be watched; else Refused."""
    job, name = issue._takes_issues(c, job_id)
    if not (job["suite"] or "").strip():
        raise Refused(f"job {job_id} has no SUITE, so ork issue refuses each issue; run ork plan-set {job_id} --suite <cmd>")
    if _no_budget(c):
        raise Refused(_no_budget(c))
    if queue.restored() is not None:
        raise Refused("ork.db is a restored copy whose queue is still drained; look at its loops, then run ork loop drain --off")
    for _, said in _watching(c):
        if said["job"] != job_id and _names(c, said) & {name, *names}:
            raise Refused(f"job {said['job']} watches {name} already; run ork issue watch {said['job']} off first")
    return job, name


def _claimed_elsewhere(c, names):
    """What earlier rows remember of issues that another ork had the claim of, so that off and on does not forget it."""
    out = {}
    for r in c.execute("SELECT payload FROM outbox WHERE kind=? ORDER BY id", (KIND,)).fetchall():
        said = json.loads(r["payload"])
        if names & set(said["names"]):
            out.update({n: known for n, known in said["issues"].items() if known.get("other")})
    return out


def _turn_on(job_id):
    c, since = schema.db(), post.clock()
    job, name = _may_watch(c, job_id, ())
    rows = issues.mine(job["repo"], name)
    names = {name, *(x["name"] for x in rows)}
    with core.locked(), c:
        if _may_watch(c, job_id, names)[1] != name:
            raise Refused(f"the origin of job {job_id} is no longer {name}; run it again")
        before = [said["since"] for _, said in _watching(c) if said["job"] == job_id]
        if before:
            since = before[0]
        else:
            post.outbox_add(c, KIND, None, {"on": True, "job": job_id, "since": since, "names": sorted(names), "told": {},
                                            "issues": _claimed_elsewhere(c, names), "outbox_failed": True})
            core.event(c, job_id, job_id, KIND, "on")
    older = sum(x["created"] < since and TAKE in x["labels"] for x in rows)
    print(f"{job_id} watches {name} since {_local(since)}: ork looks about every {LOOK_S // 60} minutes and starts ork issue on "
          f"new issues\nissues that an agent opens with this login are taken too, unless they have the label {FOUND}\n"
          f"older open issues with the label {TAKE}, which are taken too: {older}")


def _end(c, rid, job_id, why):
    _save(c, rid, on=False)
    c.execute("UPDATE outbox SET state='done' WHERE id=?", (rid,))
    core.event(c, job_id, job_id, KIND, why)


def end_all(c):
    """Turn watching off everywhere (the caller holds the state lock and commits); the jobs that were watched."""
    rows = _watching(c)
    for rid, said in rows:
        _end(c, rid, said["job"], "off, restored copy")
    return [said["job"] for _, said in rows]


def _turn_off(job_id):
    c = schema.db()
    with core.locked(), c:
        mine = [rid for rid, said in _watching(c) if said["job"] == job_id]
        if not mine:
            core.get_job(c, job_id)
        for rid in mine:
            _end(c, rid, job_id, "off")
    print(f"{job_id} is no longer watched; its loops go on" if mine else f"{job_id} is not watched")


def _local(ts):
    return time.strftime(listing.SHOW_TIME, time.localtime(store.loop_epoch(ts)))


def _list():
    c = schema.db()
    rows = _watching(c)
    for _, said in rows:
        at, result = said.get("last") or (None, None)
        print(f"{said['job']} watches {', '.join(said['names'])} since {_local(said['since'])}\n  last look: "
              + (f"{_local(at)}, {result}" if at else "none yet"))
        for n, known in said["issues"].items():
            tries = f" (failed {known['fails']} times)" if known["fails"] else ""
            print(f"  not taken: #{n}{tries}: {known['why']}")
    if not rows:
        print("no job is watched")


def _waits_for_person(c, r):
    """What run r waits for when only a person can move it on, else None. A ready pull request still waits while its land
    step only looks at it."""
    if r["state"] == "parked":
        return f"parked, {r['park_reason']}"
    if r["state"] == "paused":
        return "paused"
    loop = c.execute("SELECT * FROM loops WHERE id=?", (r["id"],)).fetchone()
    if r["state"] not in ("waiting:merge", "running", "waiting:admission") or loop["phase"] != "land":
        return None
    try:
        person = store.person_merges(store.loop_cfg(c, loop))
    except store.CORRUPT_CONFIG:
        return None
    if not person or store.ready_since(c, loop) is None:
        return None
    return f"PR #{core.get_attempt(c, loop['attempt'])['pr']} is ready, merge or close it"


def _stuck(c, held, said):
    """(run, what it waits for) of each place when they are to be told now, because only a person can have moved them for
    STUCK_S and that was not told since a place got free; else []. said["stuck_told"] has the runs that had the places at
    the last look since the telling, so that fewer than PLACES of them left means that a place got free."""
    ids = [r["id"] for r in held]
    before = said.get("stuck_told")
    told = isinstance(before, list) and len(set(before) & set(ids)) >= PLACES
    said["stuck_told"] = ids if told else None
    waits = [(r, _waits_for_person(c, r)) for r in held]
    if len(held) < PLACES or not all(why for _, why in waits):
        said["stuck"] = None
        return []
    if not said.get("stuck") or said["stuck"][0] != ids:
        said["stuck"] = [ids, post.clock()]
        return []
    due = not told and store.loop_clock() - store.loop_epoch(said["stuck"][1]) >= STUCK_S
    return waits if due else []


def _wanted(x, since):
    return TAKE in x["labels"] or (x["created"] >= since and FOUND not in x["labels"])


def _again(x, known):
    """Whether issue x is asked now, after what is known of an earlier try."""
    if not known:
        return True
    if known.get("other"):
        return False
    return 0 < known["fails"] < FAILS or known["updated"] != x["updated"] \
        or store.loop_clock() - store.loop_epoch(known["at"]) >= DAY_S


def _try(c, job_id, x, known, may):
    """Start issue x: None, or what to remember of it."""
    seen = {"updated": x["updated"], "at": post.clock(), "told": known.get("told", []), "fails": 0}
    try:
        issue.start(c, job_id, x["number"], may)
    except (_Over, issue.JobRefused):
        raise
    except issue.ClaimedElsewhere as e:
        return {**seen, "why": store.why_line(str(e)), "other": True}
    except Refused as e:
        return {**seen, "why": store.why_line(str(e))}
    except Exception as e:
        integrity.stop_if_damaged(e)
        c.rollback()
        return {**seen, "why": store.why_line(f"{type(e).__name__}: {e}"), "fails": known.get("fails", 0) + 1}
    return None


def _tell_refused(said, tells):
    """One notification for what is refused and was not told yet."""
    new = []
    for n, known in said["issues"].items():
        if not known.get("other") and (not known["fails"] or known["fails"] >= FAILS) and known["why"] not in known["told"]:
            known["told"] = [*known["told"], known["why"]]
            new.append(f"#{n}: {known['why']}")
    if new:
        tells.append("ork did not take these issues, and asks again when one changes or after a day:\n" + "\n".join(new))


def _ask(c, said):
    """Ask GitHub for the issues: (names of the repository, what is known of earlier tries, the issues to try now). said
    gets what is found."""
    job, name = issue._takes_issues(c, said["job"])
    rows = issues.mine(job["repo"], name)
    names = _names(c, said) | {x["name"] for x in rows}
    has = {r["number"] for r in _runs(c, names)}
    rows = [x for x in rows if x["number"] not in has]
    known = {n: v for n, v in said["issues"].items() if n in {str(x["number"]) for x in rows}}
    said.update(names=sorted(names), issues=known, bad=None, outage=False)
    due = [x for x in rows if _wanted(x, said["since"]) and _again(x, known.get(str(x["number"])))]
    due.sort(key=lambda x: known.get(str(x["number"]), {}).get("fails", 0) > 0)
    return names, known, due


def _tell_full(c, said, waits, tells):
    """Ask GitHub whether an issue waits for a place, and then tell what has the places: the result in words."""
    held = [r for r, _ in waits]
    if not _ask(c, said)[2]:
        return f"no issue waits, and {_have_places(held)}"
    said["stuck_told"] = [r["id"] for r in held]
    runs = "; ".join(f"L{r['id']} {r['job']} T{r['n']} (#{r['number']}): {why}" for r, why in waits)
    tells.append(f"ork takes no new issue, because these runs have all places: {runs}. ork loop show <L-id> says why; go on "
                 "with ork loop resume <L-id>, or end one with ork loop cancel <L-id>")
    return f"an issue waits, and {_have_places(held)}"


def _take(c, rid, said, tells):
    """Ask GitHub for the issues and start those that may be taken: the result in words. said and tells get what is found."""
    names, known, due = _ask(c, said)

    def may(c):
        why = None if _payload(c, rid)["on"] else "watching was turned off"
        why = why or "; ".join(_unfit(c, said["job"]).values()) or _full(c, names)
        if why:
            raise _Over(why)
    took, end = [], ""
    try:
        for x in due[:MOST]:
            may(c)
            n = str(x["number"])
            found = _try(c, said["job"], x, known.get(n, {}), may)
            if found:
                known[n] = found
            else:
                known.pop(n, None)
                took.append(f"#{n}")
                said["told"].pop("start", None)
    except _Over as e:
        end = f"; then no more: {e}"
    except issue.JobRefused as e:
        end = f"; then no more: {e.why}"
        if said["told"].get("start") != e.why:
            said["told"]["start"] = e.why
            tells.append(f"ork takes no issue until this is put right in the job: {e.why}")
    _tell_refused(said, tells)
    return f"took {', '.join(took) or 'no issue'}{end}"


def _look(c, rid, said, tells):
    """One look: its result in words, or None when the job is not worked on any more."""
    job = c.execute("SELECT state FROM jobs WHERE id=?", (said["job"],)).fetchone()
    if not job or job["state"] not in ("next", "open"):
        tells.append(f"watching has ended, because the job is {job['state'] if job else 'gone'}")
        return None
    unfit, names = _unfit(c, said["job"]), _names(c, said)
    tells += [f"ork takes no issue: {why}" for topic, why in unfit.items() if said["told"].get(topic) != why]
    said["told"] = {**({"start": said["told"]["start"]} if "start" in said["told"] else {}), **unfit}
    waits = _stuck(c, _placed(c, names), said)
    if waits and not unfit and not _closed(c):
        return _tell_full(c, said, waits, tells)
    why = "; ".join(unfit.values()) or _full(c, names)
    return f"GitHub not asked: {why}" if why else _take(c, rid, said, tells)


def look(c, r):
    """post.step_post's handler of an issue-watch row: (detail, after(c)). after reads the switch again, in the transaction
    that ends the row, so that an off during the look stays."""
    said, tells = _payload(c, r["id"]), []
    if not said["on"]:
        return f"{said['job']}: not watched any more", None
    bad = said.get("bad") or post.clock()
    try:
        result = _look(c, r["id"], said, tells)
    except Exception as e:
        integrity.stop_if_damaged(e)
        c.rollback()
        with core.locked(), c:
            _save(c, r["id"], bad=bad, last=[post.clock(), store.why_line(f"failed: {type(e).__name__}: {e}")])
        raise
    said["last"] = [post.clock(), store.why_line(result or "ended")]

    def after(c):
        said["on"] = _payload(c, r["id"])["on"]
        for text in tells:
            _tell(c, said["job"], text)
        _save(c, r["id"], **said)
        if said["on"] and result is None:
            _end(c, r["id"], said["job"], "off, the job is not in next or open")
        elif said["on"]:
            answer.due_again(c, r["id"], LOOK_S)
    return f"{said['job']}: {said['last'][1]}", after


def _tell(c, job_id, text):
    post.outbox_add(c, "notify", None, {"reason": KIND, "text": f"{job_id}, ork issue watch: {text}"})


post.OUTBOX_KINDS[KIND] = look


def failed(c, r, detail):
    """post.row_failed's hook: one try an hour without an end, and one notification after a day without a look that worked."""
    said = _payload(c, r["id"])
    if not said["on"]:
        c.execute("UPDATE outbox SET state='done' WHERE id=?", (r["id"],))
        return
    bad = said.get("bad") or post.clock()
    late = store.loop_clock() >= store.loop_epoch(bad) + DAY_S
    if late and not said.get("outage"):
        _tell(c, said["job"], f"no look at the issues worked since {_local(bad)}, and ork tries again every hour: "
                              f"{core.tail(detail, 3)}")
    answer.due_again(c, r["id"], AGAIN_S, post.MAX_ATTEMPTS - 1, bad=bad, outage=late or bool(said.get("outage")))


post.OUTBOX_FAILED[KIND] = failed
