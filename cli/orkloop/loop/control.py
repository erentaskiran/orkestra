"""Ork loop resume, answer, cancel and drain."""
import contextlib
import json
import os
import sys

from . import allow, post, queue, store, systemd
from .admission import loop_usd_limit
from ..attempt import states
from ..attempt.prepare import path_problems
from ..state import core, schema
from ..step import briefing, proofrun, pullrequest, steps, verify
from .phase import LOOP_PHASES, loop_transition
from ..state.config import LOOP_KEYS, loop_sets
from ..state.core import Refused, Usage


def args_loop_resume(ls):
    y = ls.add_parser("resume", help="continue a paused or parked loop on the next tick")
    y.add_argument("loop", nargs="?", help="L<id>")
    y.add_argument("--all", action="store_true", help="end `ork loop pause --all`: resume the loops it has paused and"
                   " start queued loops again")
    y.add_argument("--phase", help="parked loop: re-enter this phase (one it has reached)")
    y.add_argument("--add-rounds", type=int, help="raise max_rounds and max_total_rounds by n (parked default:"
                   " enough for one more round)")
    y.add_argument("--set", action="append", metavar="K=V", help="raise a limit, loop.round_timeout_min,"
                   " loop.step_timeout_min, loop.unit_memory_max or budget.loop_usd (which it only raises), or correct"
                   " loop.ci.expect or loop.ci.missing_min (repeatable); on a running or waiting loop it changes"
                   " nothing else")
    y.add_argument("--take-job-suite", action="store_true", help="give the loop the job's current SUITE and SETUP"
                   " in place of the ones it was created with; also on a queued, running or waiting loop, which"
                   " keeps its state")
    y.add_argument("--allow-file", action="append", metavar="PATH", help="paused or parked loop: the rounds after"
                   " this may change the file beside what the brief lists (repeatable; exact files only)")
    y.add_argument("--allow-change", action="append", metavar="PATH", help="parked loop: the rounds after this may"
                   " make the change of the file that the stop shows, and nothing else in it (repeatable)")
    y.add_argument("--since", type=int, help="refuse when the loop has moved since this number (`since` of ork"
                   " snapshot), or when without --phase the resume would override a block")
    y.set_defaults(f=cmd_loop_resume, move=states.move, note=None)


def args_loop_answer(ls):
    y = ls.add_parser("answer", help="write the text on stdin as the user's note and resume the loop, both or nothing")
    y.add_argument("loop", help="L<id>")
    y.add_argument("--since", type=int, required=True, help="the loop's `since` of ork snapshot; refused when the"
                   " loop has moved")
    y.add_argument("--add-rounds", type=int, help="as for ork loop resume")
    y.set_defaults(f=cmd_loop_answer, move=states.move, phase=None, set=None, take_job_suite=False, allow_file=None,
                   allow_change=None, all=False)


def args_loop_cancel(ls):
    y = ls.add_parser("cancel", help="stop a loop's running unit; attempt kept, loop cancelled, worktree stays")
    y.add_argument("loop", help="L<id>"); y.set_defaults(f=cmd_loop_cancel, move=states.move)
    y.add_argument("--queued", action="store_true", help="cancel only a loop that has not started: no unit of it ever"
                   " began")
    y.add_argument("--since", type=int, help="the loop's `since` of ork snapshot; refused when the loop has moved")


def args_loop_drain(ls):
    y = ls.add_parser("drain", help="start no queued loop; running loops go on to done or parked (until --off)")
    y.add_argument("--off", action="store_true", help="lift the drain: queued loops start again")
    y.set_defaults(f=cmd_loop_drain)


LIVE_STATES = ("running", "waiting:admission", "waiting:budget", "waiting:provider", "waiting:merge")
VERIFY_AHEAD = (*LOOP_PHASES[:LOOP_PHASES.index("verify") + 1], "judge")
RESUME_SET_KEYS = ("loop.round_timeout_min", "loop.step_timeout_min", "loop.unit_memory_max", "budget.loop_usd",
                   "loop.ci.expect", "loop.ci.missing_min")
TAKEN = "has the job's SUITE and SETUP"


def resume_sets(pairs):
    """The --set pairs of `ork loop resume`, all checked before any is used: unknown key, a value that
    loop_sets refuses or a key given more than once -> Usage, a known key outside RESUME_SET_KEYS -> Refused."""
    sets = loop_sets(pairs, "S")
    for key in sets:
        if key not in RESUME_SET_KEYS:
            raise Refused(f"{key} cannot be set by resume; only {', '.join(RESUME_SET_KEYS[:-1])} and "
                          f"{RESUME_SET_KEYS[-1]}")
    keys = [pair.partition("=")[0] for pair in pairs or ()]
    for key in keys:
        if keys.count(key) > 1:
            raise Usage(f"{key} is given more than once; set each key once")
    return sets


def refuse_no_raise(loop, sets):
    """Refused when sets has a budget.loop_usd that is not above both the limit of loop and what it has spent."""
    value = sets.get("budget.loop_usd")
    if value is None:
        return
    ref = f"L{loop['id']}"
    limit = loop_usd_limit({key: v["value"] for key, v in json.loads(loop["config"]).items()})
    if limit is None:
        raise Refused(f"budget.loop_usd {value} is no raise: {ref} has no cap")
    new = loop_usd_limit({"budget.loop_usd": value})
    if new is None or new <= limit:
        raise Refused(f"budget.loop_usd {value} is not above the present limit of {ref}, {limit:.15g}")
    spent = round(loop["usd"] or 0, 6)
    if new <= spent:
        raise Refused(f"budget.loop_usd {value} is not above what {ref} has spent, {spent:.15g}")


def apply_sets(config, sets):
    """Write the checked limits and loop.ci values into a loop's frozen config at level resume; returns
    'key old -> new'. The old value of a key the loop was created without is its default."""
    changed = []
    for key, value in sets.items():
        changed.append(f"{key} {config[key]['value'] if key in config else LOOP_KEYS[key][0]} -> {value}")
        config[key] = {"value": value, "level": "resume"}
    return changed


def take_job(c, loop, config):
    """Put the job's current SUITE and SETUP into config, the loop's frozen config that the caller writes back
    (#368); returns the texts for the event, none when nothing changes. For a task with a brief a change is refused
    unless the last passing brief-check saw these values. A changed SUITE that the loop runs here (not
    proofrun.suite_waits) is refused when config's loop.step_path lacks its program. A change drops the loop's passed
    trial (merge_probe). A loop without stored values reads the job already, so it only stores them."""
    job, n = loop["job"], loop["n"]
    values = store.job_values(core.get_job(c, job), "resume")
    if not store.job_stored(config):
        config.update(values)
        return [store.JOB_STORED]
    changed = [key for key in store.JOB_KEYS if config[key]["value"] != values[key]["value"]]
    if not changed:
        return []
    if c.execute("SELECT brief_text FROM tasks WHERE job=? AND n=?", (job, n)).fetchone()["brief_text"]:
        row = c.execute("SELECT detail FROM checks WHERE job=? AND n=? AND kind='brief-seen' ORDER BY rowid DESC"
                        " LIMIT 1", (job, n)).fetchone()
        seen = json.loads(row["detail"]) if row else {}
        unseen = [name for key, name in store.JOB_KEYS.items() if seen.get(name) != values[key]["value"].strip()]
        if unseen:
            raise Refused(f"L{loop['id']} cannot take the job's SUITE and SETUP: the last passing brief-check did not "
                          f"see this {' and '.join(unseen)}; run ork brief-check {job} {n}")
    texts = [f"{store.JOB_KEYS[key]} {config[key]['value']!r} -> {values[key]['value']!r}" for key in changed]
    config.update(values)
    cfg = {key: v["value"] for key, v in config.items()}
    if "job.suite" in changed and cfg.get("loop.suite_junit_cmd", "unset") in ("", "unset") \
            and not proofrun.suite_waits(c, loop, cfg):
        problems = path_problems({"SUITE": cfg["job.suite"]},
                                 cfg.get("loop.step_path", LOOP_KEYS["loop.step_path"][0]))
        if problems:
            raise Refused(f"L{loop['id']} cannot take the job's SUITE and SETUP:\n- " + "\n- ".join(problems))
    c.execute("UPDATE loops SET merge_probe=NULL WHERE id=?", (loop["id"],))
    return texts


def reopen_attempt(c, lid, move):
    """A loop resumed into a phase that verify still follows takes its pr_open attempt back to live, as the sync
    step does, so that verify can be recorded. move is states.move (FLOW rules)."""
    loop = c.execute("SELECT phase, attempt FROM loops WHERE id=?", (lid,)).fetchone()
    if loop["phase"] not in VERIFY_AHEAD or not loop["attempt"]:
        return
    at = core.get_attempt(c, loop["attempt"])
    if at["state"] == "pr_open":
        move(c, at, "live", f"L{lid} resumed in {loop['phase']}")


def refuse_unverified(c, loop, phase):
    """Refused when a resume of loop enters phase, which verify does not follow, while its attempt is review_block."""
    if phase in ("review", "acceptance", "land") and loop["attempt"]:
        at = core.get_attempt(c, loop["attempt"])
        if at["state"] == "review_block":
            raise Refused(f"L{loop['id']} cannot resume in {phase} while {at['id']} is review_block; {states.way_on(at)}")


def past_block(c, loop, new):
    """What the resume of parked loop in new, a loop_transition result, overrides, "" when nothing: the block that is the
    last review of its verified head, whoever recorded it, also when a judge overruled every blocker of it (a judge is no
    person; with no blocker open only while unreviewed says so), a last block before a head that no review saw (#494), the missing review of a head that no review saw at all (#537), or
    the review that a land step asked for because checks failed and passed on the rerun (#564). Acceptance would merge that
    head without a word, so it is Refused. Land is a person's order: the head gets a `skipped` review, as from
    `ork review --dangerously-skip-review`, which ork status and the closing card list."""
    ids, head = ", ".join(str(f.get("id")) for f in new["open_blockers"]), loop["verified_head"] or ""
    rows = c.execute("SELECT * FROM reviews WHERE attempt=? ORDER BY rowid DESC", (loop["attempt"],)).fetchall()
    seen = next((r for r in rows if r["head"] == head), None)
    row = seen or next((r for r in rows if r["verdict"] != "skipped"), None)
    blocked = row and row["verdict"] == "block"
    if new["phase"] not in ("acceptance", "land"):
        return ""
    by_hand = states.by_hand(row, loop["id"])
    blocked = blocked and (ids or not by_hand or unreviewed(c, loop, rows))
    ref, repair, parts = f"L{loop['id']}", "", [skipped_rerun(c, loop, rows)]
    if seen and not (blocked and (ids or unreviewed(c, loop, rows))) or not blocked and not unreviewed(c, loop, rows):
        blocked = False
    elif blocked:
        unseen, repair = "" if seen else f"; no review of {head[:12]} since", "--phase green repairs it, " if ids else ""
        parts.insert(0, f"the block of {'a review by hand' if by_hand else 'review ' + row['thread']} at "
                        f"{(row['head'] or '?')[:12]} (open blockers: {ids or by_hand and row['blockers'] or 'none'}{unseen})")
    else:
        parts.insert(0, f"the missing review of {head[:12]} (last review: " + (
            f"{row['thread']} at {(row['head'] or '?')[:12]})" if row else "none)"))
    what = " and ".join(filter(None, parts))
    if not what:
        return ""
    if new["phase"] == "acceptance":
        raise Refused(f"{ref} cannot resume in acceptance past {what}; {repair}--phase review reviews it"
                      + (" again" if blocked else "") + (", --phase land merges it all the same" if "land" in new["reached"] else ""))
    text = f"ork loop resume {ref} --phase land overrides {what}"
    c.execute("INSERT INTO reviews(attempt, round, verdict, blockers, followups, dismissed, thread, ts, head)"
              " VALUES(?,0,'skipped',0,0,0,?,?,?)", (loop["attempt"], text, core.now(), head))
    core.event(c, loop["job"], loop["attempt"], "review-skipped", text)
    return text


def unreviewed(c, loop, rows):
    """Whether a land would merge the verified head of loop, which none of rows, the reviews of its attempt, newest first,
    has seen or whose last review is a block: not when a person approved another head of it by hand, nor in a state that no
    land step takes, such as live after a failed verify or merged."""
    if not loop["verified_head"] or not loop["attempt"]:
        return False
    at = core.get_attempt(c, loop["attempt"])
    last = next((r["verdict"] for r in rows if r["head"] == at["head"]), "block")
    return at["state"] == "verified" or at["state"] in ("approved", "pr_open") and last == "block"


def skipped_rerun(c, loop, rows):
    """The review of a rerun check that a land would skip, "" when none (#564): loop owes it for its verified head and a
    land step has asked for it, so the next one merges. A land step that has not asked yet does so itself. An override
    among rows, the reviews of the attempt, that names it settles it."""
    head, lid = loop["verified_head"], loop["id"]
    if not head or not loop["attempt"] or pullrequest._went_away_due(c, lid, head):
        return ""
    names, at = pullrequest.review_owed(c, lid, head), core.get_attempt(c, loop["attempt"])
    what = f"the review of the checks that failed and passed on the rerun ({names}) at {head[:12]}"
    if not names or at["head"] != head or at["state"] not in ("verified", "approved", "pr_open") or \
            any(r["verdict"] == "skipped" and what in (r["thread"] or "") for r in rows):
        return ""
    return what


def raise_limits(c, loop, config, add=None):
    """Raise max_rounds and max_total_rounds in config, the loop's frozen config, by add (default: enough for one more
    round) and write it; returns the texts for the event."""
    raised = []
    for key, used in (("loop.max_rounds", "blocked_rounds"), ("loop.max_total_rounds", "total_rounds")):
        old = int(config[key]["value"])
        new = old + add if add is not None else max(old, (loop[used] or 0) + 1)
        if new != old:
            config[key] = {"value": str(new), "level": "resume"}
            raised.append(f"{key} {old} -> {new}")
    c.execute("UPDATE loops SET config=? WHERE id=?", (json.dumps(config), loop["id"]))
    return raised


def cmd_loop_resume(a):
    """Q6: a paused loop runs again from the next tick. Q9: a parked loop re-enters the phase it parked in (or
    --phase, a phase it reached), with max_rounds and max_total_rounds raised by --add-rounds (default: enough
    for one more round), and may move its attempt (reopen_attempt; a.move is states.move). --set and
    --take-job-suite (take_job, #368) also work on a running or waiting loop, and --take-job-suite alone on a
    queued one: they change its config and leave its state. --since refuses a loop that has moved, and without
    --phase a resume that past_block would let override something. a.note, the text of `ork loop answer`, is
    written in the same transaction. --all is resume_all."""
    if bool(a.loop) == a.all:
        raise Usage("ork loop resume needs a loop id or --all, not both")
    if a.all:
        if a.phase or a.set or a.take_job_suite or a.allow_file or a.allow_change or a.add_rounds is not None \
                or a.since is not None:
            raise Refused("ork loop resume --all takes no other option")
        resume_all()
        return
    if a.add_rounds is not None and a.add_rounds < 1:
        raise Usage("--add-rounds must be 1 or more")
    sets = resume_sets(a.set)
    with core.locked(), contextlib.closing(schema.db()) as c:
        loop = queue.get_loop(c, a.loop)
        lid, ref = loop["id"], f"L{loop['id']}"
        if a.since is not None and has_moved(c, loop, a.since):
            raise Refused(f"{ref} has moved since {a.since}; look at it again (ork loop show {ref}) before you"
                          " answer or resume it")
        if a.allow_file is not None and loop["state"] not in ("paused", "parked"):
            raise Refused(f"{ref} is {loop['state']}; --allow-file works only on a paused or parked loop, and nothing"
                          " is changed")
        if a.allow_change is not None and loop["state"] not in ("paused", "parked"):
            raise Refused(f"{ref} is {loop['state']}; --allow-change works only on a parked loop, and nothing is changed")
        queued = a.take_job_suite and loop["state"] == "queued"
        if queued and (sets or a.phase or a.add_rounds is not None):
            raise Refused(f"{ref} is queued; --take-job-suite works on it only without another option")
        if loop["state"] in (*LIVE_STATES, "paused", "parked"):
            refuse_no_raise(loop, sets)
        if queued or (sets or a.take_job_suite) and loop["state"] in LIVE_STATES:
            if a.phase or a.add_rounds is not None:
                raise Refused(f"{ref} is {loop['state']}; " + (
                    "--take-job-suite changes its SUITE and SETUP" if a.take_job_suite else
                    "--set alone changes its limits and loop.ci keys") + ", not --phase or --add-rounds")
            config = json.loads(loop["config"])
            changed = apply_sets(config, sets) + (take_job(c, loop, config) if a.take_job_suite else [])
            if changed:
                c.execute("UPDATE loops SET config=? WHERE id=?", (json.dumps(config), lid))
                core.event(c, loop["job"], ref, "loop-config", "; ".join(changed))
                c.commit()
            for key, value in sets.items():
                print(f"{ref} {key} = {value}")
            if a.take_job_suite:
                print(f"{ref} {TAKEN}")
            return
        if loop["state"] not in ("paused", "parked"):
            raise Refused(f"{ref} is {loop['state']}; only a paused or parked loop can be resumed")
        if loop["state"] == "paused" and a.phase:
            raise Refused(f"{ref} is paused, not parked: --phase applies to a parked loop")
        allowed = checked_files(c, loop, a.allow_file or ())
        changes = checked_changes(c, loop, a.allow_change or ())
        if a.note is not None:
            post.dossier_add(c, lid, post.USER_SECTION, post.USER, a.note)
        config, raised, past = json.loads(loop["config"]), [], ""
        raised += apply_sets(config, sets)
        if a.take_job_suite:
            raised += take_job(c, loop, config)
        if raised:
            c.execute("UPDATE loops SET config=? WHERE id=?", (json.dumps(config), lid))
        if loop["state"] == "parked" or a.add_rounds is not None:
            raised += raise_limits(c, loop, config, a.add_rounds)
            loop = c.execute("SELECT * FROM loops WHERE id=?", (lid,)).fetchone()
        store.end_merge_wait(c, lid)
        phase = loop["phase"]
        if loop["state"] == "paused":
            refuse_unverified(c, loop, loop["phase"])
            run_paused(c, lid)
        else:
            c.execute("UPDATE loops SET held_all=NULL WHERE id=?", (lid,))
            cfg = store.loop_cfg(c, loop)
            new = loop_transition(store.loop_state(c, loop, cfg), f"resume:{a.phase}" if a.phase else "resume", cfg)
            phase = new["phase"]
            refuse_unverified(c, loop, phase)
            past = past_block(c, loop, new)
            if past and a.since is not None and not a.phase:
                raise Refused(f"{ref} is not resumed, and nothing is changed: {past}. With --since only --phase does"
                              " that")
            store.loop_apply(c, loop, new)
            reopen_attempt(c, lid, a.move)
        if allowed:
            allow.add(c, lid, allowed)
            core.event(c, loop["job"], ref, "files-allowed", ", ".join(allowed))
        if changes:
            for path, change, seen in changes:
                allow.add_change(c, lid, path, change, seen)
            core.event(c, loop["job"], ref, "change-allowed", ", ".join(path for path, _, _ in changes))
        core.event(c, loop["job"], ref, "resumed", "; ".join([f"in {phase}", *raised]))
        c.commit()
    for key, value in sets.items():
        print(f"{ref} {key} = {value}")
    if a.take_job_suite:
        print(f"{ref} {TAKEN}")
    if past:
        print(f"{past}; ork status lists it as a skipped review")
    print(f"{ref} resumed")


def run_paused(c, lid):
    c.execute("UPDATE loops SET state='running', held_all=NULL, updated=? WHERE id=?", (core.now(), lid))


def resume_all():
    """End `ork loop pause --all`: the loops it has paused run again; a loop that a person paused stays paused."""
    lines = []
    with core.locked(), contextlib.closing(schema.db()) as c:
        for loop in c.execute("SELECT * FROM loops WHERE state='paused' AND held_all IS NOT NULL ORDER BY id"
                              ).fetchall():
            ref = f"L{loop['id']}"
            try:
                refuse_unverified(c, loop, loop["phase"])
            except Refused as e:
                lines.append(f"{ref} stays paused: {e}")
                continue
            store.end_merge_wait(c, loop["id"])
            run_paused(c, loop["id"])
            core.event(c, loop["job"], ref, "resumed", f"in {loop['phase']}")
            lines.append(f"{ref} resumed")
        c.execute("UPDATE loops SET held_all=NULL")
        c.commit()
        with contextlib.suppress(FileNotFoundError):
            os.remove(queue.pause_all_flag())
    for line in lines:
        print(line)


def checked_changes(c, loop, typed):
    """(path, change, file text) for each path of --allow-change: the change that the present stop shows, checked
    before anything is written."""
    if not typed:
        return []
    from . import stops
    names = checked_files(c, loop, typed, "--allow-change")
    cfg = stops.frozen(loop["config"])
    rows = {}
    if loop["state"] == "parked" and cfg is not None:
        units = c.execute("SELECT * FROM loop_units WHERE loop=? ORDER BY seq, id", (loop["id"],)).fetchall()
        rows = {r["wants"]: r for r in stops.judged(c, loop, cfg, units, [])[1] if r["limit"] == "files"}
    out = []
    for name in names:
        change = rows.get(name, {}).get("change")
        seen = stops.work_file(c, loop, name)
        if change is None or allow.change_in(seen, change) is None:
            raise Refused(f"--allow-change {name}: the stop of L{loop['id']} shows no change for this file; nothing is"
                          " allowed and nothing is changed")
        out.append((name, change, seen))
    return out


def checked_files(c, loop, typed, option="--allow-file"):
    """The paths of --allow-file, each one checked before anything is written (allow.checked)."""
    if not typed:
        return []
    wt, base, fixed = core.get_job(c, loop["job"])["repo"], "HEAD", []
    if loop["attempt"]:
        at = core.get_attempt(c, loop["attempt"])
        wt, base = at["wt"], at["base_sha"]
        fixed = briefing.fixed_tests(c, wt, loop["id"], base)[1]

    def folder(path):
        return any(steps.step_git(wt, "--literal-pathspecs", "ls-tree", ref, "--", path).startswith("040000 ")
                   for ref in (base, "HEAD"))

    protected = verify._globs(store.loop_cfg(c, loop)["loop.protected_globs"])
    return list(dict.fromkeys(allow.checked(p, wt, folder, fixed, protected, option) for p in typed))


def cmd_loop_answer(a):
    """The user's answer to a loop: the note of `ork loop say --by user` and the resume, both or nothing. stdin is
    read before the state lock is taken: one that nobody closes would hold up the runner."""
    try:
        a.note = sys.stdin.buffer.read().decode("utf-8").strip()
    except UnicodeDecodeError:
        raise Usage("ork loop answer needs UTF-8 text on stdin") from None
    if not a.note or "\0" in a.note:
        raise Usage("ork loop answer needs a non-empty text without NUL on stdin")
    cmd_loop_resume(a)


def has_moved(c, loop, since):
    """Whether since is no longer the `since` that ork snapshot gives for the loop."""
    ends = [u["ended"] for u in c.execute("SELECT ended FROM loop_units WHERE loop=?", (loop["id"],))]
    return since != store.since(loop["updated"], ends)


def cmd_loop_cancel(a):
    """Q6: the loop is cancelled and its attempt kept (design §14) in one commit, so no tick retries the unit
    that is stopped next; the worktree and dossier stay. a.move is states.move (FLOW rules). --queued and --since
    are looked at under the same lock as the change, so no start comes between them."""
    with core.locked():
        c = schema.db()
        loop = queue.get_loop(c, a.loop)
        lid, ref = loop["id"], f"L{loop['id']}"
        if loop["state"] in ("done", "cancelled"):
            raise Refused(f"{ref} is {loop['state']}")
        if a.queued and c.execute("SELECT 1 FROM loop_units WHERE loop=?", (lid,)).fetchone():
            raise Refused(f"{ref} has started, so --queued does not cancel it")
        if a.since is not None and has_moved(c, loop, a.since):
            raise Refused(f"{ref} has moved since {a.since}; look at it again (ork loop show {ref}) before you"
                          " cancel it")
        c.execute("UPDATE loops SET state='cancelled', heavy_since=NULL, updated=? WHERE id=?", (core.now(), lid))
        c.execute("DELETE FROM loop_queue WHERE job=? AND n=?", (loop["job"], loop["n"]))
        detail = f"was {loop['phase']}/{loop['state']}"
        said = []
        if loop["attempt"]:
            at = core.get_attempt(c, loop["attempt"])
            if at["pr"] and at["state"] not in ("merged", "cleaned"):
                said.append(f"ork leaves PR #{at['pr']} as it is; if it is still open, close it before the task runs again, or both can be merged")
            try:
                a.move(c, at, "kept", f"loop {ref} cancelled")
                detail += f"; attempt {at['id']} kept"
            except Refused as e:
                detail += f"; attempt {at['id']} stays {at['state']} ({e})"
        units = c.execute("SELECT unit, dir FROM loop_units WHERE loop=? AND outcome IS NULL AND unit IS NOT NULL",
                          (lid,)).fetchall()
        core.event(c, loop["job"], ref, "cancelled", detail)
        c.commit()
    said += [f"stopped {u['unit']}" if systemd.loop_stop(u["unit"], u["dir"]) else
             f"systemd does not know {u['unit']}, which ended or did not start in time" for u in units]
    print("; ".join([f"{ref} cancelled", *said]))


def cmd_loop_drain(a):
    """Q6: no queued loop starts; running loops go on to done or parked. The drain holds until
    `ork loop drain --off` (D7): the runner never lifts it."""
    if a.off:
        with core.locked():
            c = schema.db()
            if not queue.draining():
                print("not draining")
                return
            os.remove(queue.drain_flag())
            q = len(queue.queued_loops(c))
            core.event(c, None, "loops", "drained", f"off: {q} queued start again")
            c.commit()
        print(f"drain off: {q} queued start again")
        return
    with core.locked():
        c = schema.db()
        os.makedirs(os.path.dirname(queue.drain_flag()), exist_ok=True)
        if not queue.draining():
            with open(queue.drain_flag(), "w") as f:
                f.write(core.now())
        q = len(queue.queued_loops(c))
        marks = ",".join("?" * len(LIVE_STATES))
        r = c.execute(f"SELECT COUNT(*) FROM loops WHERE state IN ({marks})", LIVE_STATES).fetchone()[0]
        core.event(c, None, "loops", "drained", f"{q} queued stay queued; {r} running go on")
        c.commit()
    print(f"draining: {q} queued stay queued, {r} running go on")
