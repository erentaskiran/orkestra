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
- **A blocking finding whose proof command could not run** stands only when ork sees that from the output or the exit code. It knows the messages of the shell and of `python -m`. Behind a pipe, a program that `env`, `timeout`, `xargs` or `make` does not find looks like a command that ran. So does a test that starts but cannot import a module. When the expected text is missing then, the finding is dropped.
- **`ork issue` is a trial.** It looks at who opened the issue, not at who edited it since: on GitHub everybody with write access to the repository can change its text. Two jobs that name the same repository differently, such as before and after a rename, can both take one issue ([#638](https://github.com/erentaskiran/orkestra/issues/638)).
- **Git hooks of a local merge run in a temporary worktree.** No branch is checked out there, and a program that is installed only in your checkout (`node_modules`, `.venv`) is not there: a hook that needs it fails, and the loop parks with its text. To merge by hand, run `git merge --no-ff <branch>` in the checkout, then `ork loop resume <L-id>`, or `ork land <attempt>` without a loop. A `post-merge` hook runs twice, there and in the checkout. The last move of your base branch happens in the checkout: a `reference-transaction` hook that refuses it leaves the files of the merge staged there, and the loop waits for a clean checkout. When you changed nothing else since, `git reset --hard` puts it back.

## Going on without you

A loop does not go on by itself, even after the cause is gone, when

- the sandbox check that the runner repeats after an update of `claude` keeps failing;
- a criterion names a test command that cannot start on your machine, and the contract that was written again names one too. The last check cannot judge it, and the loop parks with `cannot-tell`. Name the right command with `ork loop say <L-id> "<note>"`, then run `ork loop resume <L-id> --phase contract`;
- it is in `start` or `sync` and the git server stays away for longer than about five hours: it has then used its five automatic resumes. A loop that lands waits up to `loop.merge_wait_max_h`. A git server that is reached over SSH, accepts the connection and does not answer counts as away: ork ends a git command that talks to it after 20 minutes, a push after 50. Over HTTP the wait ends after 5 minutes of silence;
- systemd starts nothing for a while, and the loop had used its five automatic resumes before;
- a git process that was killed left a lock file behind.

Fix the cause, then run `ork loop resume <L-id>`.

`ork loop cancel` asks systemd for about two seconds for a unit that is just being started. When systemd takes longer, cancel says that systemd does not know the unit, and the unit can still run to its end.
