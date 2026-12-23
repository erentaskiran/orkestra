# Limits

What ork does not do, or gets wrong today. Validate every machine with `ork loop runner --check` before you leave it alone.

## Platform

- `ork loop` runs only on Linux, with `systemd --user` and `bwrap`.
- Its rounds run only with the `claude` CLI.
- It has run almost only on this repository, see [the numbers](numbers.md).
- All state is in one local SQLite database. Machines do not share it.

## Merging

- **A later merge can break a `built` promise.** ork finds that only after a merge that went through ork, and does not hold the merge back.
- **A rewritten base needs you.** When someone takes a commit out of the base branch with a force push, ork merges no attempt that stands on that commit. The loop parks and names the commit: put it back and resume, or cancel the loop and enqueue the task again. ork checks this only when it merges, so an auto-merge that a person or an older ork queued on GitHub is not covered. Neither is a branch into which an agent itself merged the commit.
- **A GitHub check that fails and then passes** gets a review before the merge only when GitHub still has the log of the failed job. Without a log the loop merges.
- **Scope is checked only with a brief.** Without `EDIT` and `CREATE` lines ork does not know which files belong to a task. Protected files are checked in any case.
- **Only known formats of secrets are found** in a diff, see [the sandbox](how-it-works.md#the-sandbox).
- **A git hook that refuses a local merge.** When a `commit-msg` or `pre-merge-commit` hook of your repository refuses a local merge, ork leaves the started merge in your checkout, and the loop says that you have uncommitted changes. `git merge --continue` finishes it once the hook passes; `git merge --abort` takes it back, but the loop tries again ([#614](https://github.com/erentaskiran/orkestra/issues/614)).

## Going on without you

A loop does not go on by itself, even after the cause is gone, when

- **a criterion names a command that does not exist on your machine**, such as `python -m pytest` where only `pytest` is installed. The work is finished and reviewed then, but the last check cannot judge it and the loop parks with `cannot-tell`. Seen in 1 of 9 live runs of the quick start ([#623](https://github.com/erentaskiran/orkestra/issues/623)). Name the right command with `ork loop say <L-id> "<note>"`, then `ork loop resume <L-id> --phase contract` has the criteria written again;
- the sandbox check that the runner repeats after an update of `claude` keeps failing;
- it is in `start` or `sync` and the git server stays away for longer than about five hours: it has then used its five automatic resumes. A loop that lands waits up to `loop.merge_wait_max_h`. A git server that is reached over SSH, accepts the connection and does not answer counts as away: ork ends a git command that talks to it after 20 minutes, a push after 50. Over HTTP the wait ends after 5 minutes of silence;
- systemd starts nothing for a while, and the loop had used its five automatic resumes before;
- a git process that was killed left a lock file behind.

Fix the cause, then run `ork loop resume <L-id>`.

`ork loop cancel` asks systemd for about two seconds for a unit that is just being started. When systemd takes longer, cancel says that systemd does not know the unit, and the unit can still run to its end.
