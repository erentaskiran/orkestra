"""The brief round's tests: which files ork commits, the clean-up, and the brief that the runner stores.

The commit step calls stage before the commit and finish after it, also when a retry finds the commit made. The runner
holds the lock of ork, so it reads no git: finish leaves the brief in inputs.BRIEF_FILE in the folder of the round."""
import json
import os
import posixpath

from . import redphase, steps, verify
from ..brief import render
from ..guards.guards import match_globs
from ..round import inputs
from ..state import briefs, core


def _paths(wt, *args):
    return [p for p in steps.step_git(wt, *args).split("\0") if p]


def _base_files(wt, base, head):
    """The files of the commit where head left base: after a sync the base of the attempt is a newer one."""
    fork = steps.step_git(wt, "merge-base", base, head).strip()
    return set(_paths(wt, "ls-tree", "-r", "--name-only", "-z", fork))


def fixed_tests(c, wt, lid, base):
    """(sha of the newest brief commit of loop lid, its files that the base does not have), (None, []) without one."""
    row = c.execute("SELECT sha FROM loop_commits WHERE loop=? AND role='brief' ORDER BY rowid DESC LIMIT 1", (lid,)).fetchone()
    if row is None:
        return None, []
    old = _base_files(wt, base, row["sha"])
    return row["sha"], [p for p in _paths(wt, "ls-tree", "-r", "--name-only", "-z", row["sha"]) if p not in old]


def chosen(wt, names, base, cfg):
    """The paths of names that ork commits: regular files, not reached through a symlink, that match loop.test_globs and
    no protected glob and that the base does not have."""
    tests, protected = (verify._globs(cfg[k]) for k in ("loop.test_globs", "loop.protected_globs"))
    old, top = _base_files(wt, base, "HEAD"), os.path.realpath(wt)
    out = []
    for path in dict.fromkeys(posixpath.normpath(name) for name in names):
        full = os.path.join(top, path)
        if (os.path.isfile(full) and os.path.realpath(full) == full and ".git" not in path.split("/") and path not in old
                and match_globs(path, tests) and not match_globs(path, protected)):
            out.append(path)
    return out


def stage(c, ctx, rnd):
    """Stage the chosen tests of a done brief round and the end of each earlier one that its result no longer names;
    nothing for another status. What the round staged itself does not count."""
    loop, wt, result = ctx["loop"], ctx["wt"], verify._structured(rnd)
    steps.step_git(wt, "reset", "-q")
    if result["status"] != "done":
        return
    base = core.get_attempt(c, loop["attempt"])["base_sha"]
    new = chosen(wt, result["tests"], base, ctx["cfg"])
    gone = [p for p in fixed_tests(c, wt, loop["id"], base)[1] if p not in new]
    for paths, command in ((new, ("add", "-f")), (gone, ("rm", "-q", "--cached"))):
        if paths:
            steps.step_git(wt, "--literal-pathspecs", *command, "--", *paths)


def clean(wt, keep):
    """Bring the worktree back to HEAD. The tracked files come first, because a changed .gitignore must not decide what
    stays: only what a pattern of keep names and git ignores."""
    steps.step_git(wt, "reset", "-q", "--hard")
    steps.step_git(wt, "clean", "-ffdxq", *[x for k in keep for x in ("-e", k)])
    steps.step_git(wt, "clean", "-ffdq")


def finish(c, ctx, rnd, sha):
    """After the commit step recorded sha, the commit of brief round rnd or None: the clean-up, loops.red_head, and for a
    done round the brief for the runner (inputs.recorded)."""
    loop, wt, result = ctx["loop"], ctx["wt"], verify._structured(rnd)
    clean(wt, verify._globs(ctx["cfg"]["loop.setup_keep"]))
    redphase._cli_temp(wt)
    if sha:
        with core.locked():
            c.execute("UPDATE loops SET red_head=?, updated=? WHERE id=?", (sha, core.now(), loop["id"]))
            c.commit()
    if result["status"] != "done":
        return
    base = core.get_attempt(c, loop["attempt"])["base_sha"]
    title = c.execute("SELECT title FROM tasks WHERE job=? AND n=?", (loop["job"], loop["n"])).fetchone()["title"]
    old = _base_files(wt, base, "HEAD")
    text = render.brief_text(result, title, fixed_tests(c, wt, loop["id"], base)[1],
                             lambda path: any(briefs.in_scope(p, [posixpath.normpath(path)]) for p in old))
    with open(os.path.join(rnd["dir"], inputs.BRIEF_FILE), "w") as f:
        json.dump({"text": text, "accept": result["accept"]}, f)
