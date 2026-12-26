"""The commit step, and the collect that step/proofrun builds on."""
import json
import os

from . import briefing, redphase, start, steps
from ..loop import store
from ..round import collect, launch
from ..state import core
from ..guards import gaming
from ..guards.guards import secret_hits


def step_commit(c, ctx):
    """L8, design §7.2: after brief, red and green, commit the loop worktree as ork (hooks off) with the repo's author,
    the task's title as subject and `L<id> u<seq> <role>` in the body (commit_text), record the sha in loop_commits
    and, for green, a dispatches row (role implement). The staged diff is scanned first for the agent token's value
    and secret patterns: a hit commits nothing. During a merge the patterns look only at lines that neither side has in that
    file (gaming.merge_secret_hits), and a hit leaves the merge in progress. After red only its test and contract deps files are staged
    (redphase.red_stage) and the cleanup and marker scan follow (redphase.red_finish, design §6). After brief only its new
    tests are staged (briefing.stage), and once the commit is recorded everything else goes (briefing.finish). The token is read
    once, before anything changes: without one the step changes nothing and the loop waits (provider-limit)."""
    loop, u = ctx["loop"], ctx["unit"]
    rnd = start.held_round(c, u)
    bad = start.git_tamper(ctx, rnd)
    if bad:
        return bad
    try:
        token = launch.loop_auth_token(ctx["cfg"])
    except (core.Refused, OSError):
        token = ""
    if not token:
        return {"event": "provider-limit", "detail": collect.TOKEN_UNREAD}
    wt, lid = ctx["wt"], loop["id"]
    tail = f"L{lid} u{rnd['seq']} {rnd['role']}"
    msg = start.commit_text(c, loop, tail)
    mark = os.path.join(rnd["dir"], "commit.json")
    repo = core.get_job(c, loop["job"])["repo"]
    red, brief = rnd["role"] == "red", rnd["role"] == "brief"
    with core.locked(repo):
        head = steps.step_git(wt, "rev-parse", "HEAD").strip()
        parent = json.loads(store.loop_read(rnd["dir"], "commit.json") or "{}").get("parent")
        if (parent and head != parent and steps.step_git(wt, "rev-parse", "HEAD^", check=False).strip() == parent
                and steps.step_git(wt, "log", "-1", "--format=%B", "HEAD").strip().splitlines()[-1:] == [tail]):
            sha = head
        else:
            if red:
                stage = redphase.red_stage(c, ctx, rnd)
                if stage:
                    steps.step_git(wt, "--literal-pathspecs", "add", "-A", "--", *stage)
            elif brief:
                briefing.stage(c, ctx, rnd)
            else:
                steps.step_git(wt, "add", "-A")
            diff = steps.step_git(wt, "diff", "--cached", "--no-color", "--text")
            merging = steps.step_git(wt, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).strip()
            hits = secret_hits(diff, [token])
            if merging:
                hits = [h for h in hits if h.startswith("known secret")] + gaming.merge_secret_hits(wt, merging)
            if hits:
                if not merging:
                    steps.step_git(wt, "reset", "-q")
                return {"event": "secret-in-diff", "detail": "; ".join(hits)}
            if not diff.strip() and not merging:
                sha = None
            else:
                with open(mark, "w") as f:
                    json.dump({"parent": head}, f)
                steps.step_git(wt, "commit", "-q", "--no-verify", "--cleanup=whitespace", "-m", msg)
                sha = steps.step_git(wt, "rev-parse", "HEAD").strip()
    if red:
        redphase.red_finish(c, ctx, rnd, sha or head)
    if sha is None:
        if brief:
            briefing.finish(c, ctx, rnd, None)
        return {"event": "pass", "detail": "nothing to commit"}
    with core.locked():
        c.execute("INSERT OR IGNORE INTO loop_commits(loop, unit, sha, role) VALUES(?,?,?,?)",
                  (lid, rnd["id"], sha, rnd["role"]))
        if rnd["role"] == "green" and not c.execute("SELECT 1 FROM dispatches WHERE attempt=? AND role='implement'"
                                                    " AND head=?", (loop["attempt"], sha)).fetchone():
            c.execute("INSERT INTO dispatches(attempt, role, round, head, hash, path, ts) VALUES(?,?,?,?,?,?,?)",
                      (loop["attempt"], "implement", None, sha, None, rnd["dir"], core.now()))
        core.event(c, loop["job"], f"L{lid}", "committed", f"u{rnd['seq']} {rnd['role']} {sha}")
        c.commit()
    if brief:
        briefing.finish(c, ctx, rnd, sha)
    return {"event": "pass", "detail": f"committed {sha}"}


def step_collect(c, ctx):
    """After a read-only round: S4 git checks, then R7 (`git status --porcelain` must be empty), then, once red
    built the marker set, the marker scan of the worktree before green can see it (T7b, T11)."""
    rnd = start.held_round(c, ctx["unit"])
    bad = start.git_tamper(ctx, rnd)
    if bad:
        return bad
    dirty = steps.step_git(ctx["wt"], "status", "--porcelain")
    if dirty.strip():
        return {"event": "readonly-violation", "detail": f"u{rnd['seq']} {rnd['role']} changed the worktree:\n"
                                                         + core.tail(dirty, 10)}
    hits = redphase.scan_tree(ctx["wt"], redphase.loop_markers(ctx["loop"]["id"]))
    if hits:
        return {"event": "readonly-violation", "detail": f"u{rnd['seq']} {rnd['role']} left hidden-test markers in "
                                                         f"{len(hits)} worktree file(s): " + ", ".join(hits[:10])}
    return {"event": "pass", "detail": "worktree unchanged"}
