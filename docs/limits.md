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
- **Some work that may not be merged stays in the merge queue.** ork takes its entry out when the loop parks with `conflict`, `red-suite`, `failed-ci`, `ci-missing` or `refused-5-times`. It leaves the entry when the reason comes only after the park (the issue is closed or the claim is lost then) or when `ork reconcile`, run by hand while the loop is parked, is refused. It also leaves it for a rewritten base, whose loop parks with `failed-twice`, for a paused loop, and for a loop that parks with any other reason, such as `merge-wait-max`, also when ork refused the merge just before.
- **A GitHub check that fails and then passes** gets a review before the merge only when GitHub still has the log of the failed job. Without a log the loop merges.
- **Scope is checked only with a brief.** Without `EDIT` and `CREATE` lines ork does not know which files belong to a task. Protected files are checked in any case.
- **Only known formats of secrets are found** in a diff, see [the sandbox](how-it-works.md#the-sandbox).
- **A blocking finding whose proof command could not run** stands only when ork sees that from the output or the exit code. It knows the messages of the shell and of `python -m`. Behind a pipe, a program that `env`, `timeout`, `xargs` or `make` does not find looks like a command that ran. So does a test that starts but cannot import a module. When the expected text is missing then, the finding is dropped.
- **`ork issue` is a trial.** It refuses an issue whose text, title or own comments somebody else edited, and one that a task of `ork issue` already has under another name of the repository, such as the one from before a rename. Two cases stay open: a task that a person made by hand for the issue in a job with the other name, and a repository that is renamed after the first job took the issue while the second job already has the new name. ork writes comments on the issue, at most one of each kind in each loop, in public where the repository is public: after the merge the pull request and, when its reports prove it, the acceptance test; the questions of the brief round; and its reason and evidence when the issue is no work for a loop. It writes none when that text holds a private value (a token of a known form, a path below `/home`, in your own home folder or in ork's own folders, a mail address, your user or host name from four letters unless the files of the repository hold it, or a line of a note to the loop; other paths and passwords are not recognised) or when GitHub does not take the comment within a day; a notification says so. When ork may have sent the comment and cannot confirm it within a day, the notification says instead that the comment may be on the issue; ork then reads no answer to a question there, so go on with `ork loop say`. You can answer the questions by a comment on the issue: ork reads it about every 10 minutes while the loop waits, and resumes the loop. Only a comment of the issue's author below ork's question counts. ork does not judge it: "thanks" resumes the loop too. Write one comment, because ork does not read what you add after the loop went on, and it reads no answer to a second question of the same loop. ork stops looking, and tells you, when the issue is closed, its title or text changed, ork's question is gone, or somebody else edited the text or a comment of the author.
- **`ork issue watch` starts work with nobody there.** ork cannot tell an issue of the owner from one that an agent opened with the owner's login: only the label `ork-found` marks one. ork makes no second run by itself of an issue that has a run already, also after a cancel, a changed text or a reopening; `ork issue <n>` does it by hand. Two machines that watch the same repository have no common limit: each has its own two runs and its own budget, and one may take an issue whose run on the other has ended.
- **Git hooks of a local merge run in a temporary worktree.** No branch is checked out there, and a program that is installed only in your checkout (`node_modules`, `.venv`) is not there: a hook that needs it fails, and the loop parks with its text. To merge by hand, run `git merge --no-ff <branch>` in the checkout, then `ork loop resume <L-id>`, or `ork land <attempt>` without a loop. A `post-merge` hook runs twice, there and in the checkout. The last move of your base branch happens in the checkout: a `reference-transaction` hook that refuses it leaves the files of the merge staged there, and the loop waits for a clean checkout. When you changed nothing else since, `git reset --hard` puts it back.

## Going on without you

A loop does not go on by itself, even after the cause is gone, when

- the sandbox check that the runner repeats after an update of `claude` keeps failing;
- a criterion names a test command that cannot start on your machine, and the contract that was written again names one too. The last check cannot judge it, and the loop parks with `cannot-tell`. Name the right command with `ork loop say <L-id> "<note>"`, then run `ork loop resume <L-id> --phase contract`;
- its `start` or `sync` step fails five more times in a row with a network error although the git server answers, for example because only GitHub's API is away;
- it is in `start` or `sync`, its job lands locally, and the network error lasts longer than about five hours: such a job has no server that ork can ask, so the loop has then used its five automatic resumes;
- it waits for its merge longer than `loop.merge_wait_max_h` because of a fault that can last while the server is there: an ended login, a rate limit, HTTP 500, a transfer that broke off, or a push that ork ended at its time limit;
- systemd starts nothing for a while, and the loop had used its five automatic resumes before;
- a git process that was killed left a lock file behind.

Fix the cause, then run `ork loop resume <L-id>`.

A git server that cannot be reached stops no loop for good, however long it is away, unless the job lands locally. ork asks the server at most every 30 minutes, and a loop in `start` or `sync` goes on by itself within about 40 minutes after the server answers again. A loop that waits for its merge goes on waiting, and that time does not count towards `loop.merge_wait_max_h`. A ready pull request that waits for a person (`loop.merge_by=person`) has no such limit at all. After the first hour it tries less and less often, at least every 30 minutes. A git server that is reached over SSH, accepts the connection and does not answer counts as away: ork ends a git command that talks to it after 20 minutes. Over HTTP git gives up after 5 minutes of silence, and in a wait for a merge that counts as a transfer that broke off. A push is ended after 50 minutes, and that does count towards the limit, because a hook of yours can hold it too.

`ork loop cancel` asks systemd for about two seconds for a unit that is just being started. When systemd takes longer, cancel says that systemd does not know the unit, and the unit can still run to its end.

`ork loop end-command` ends nothing when ork cannot tell for certain which processes belong to the command: when the agent runs two commands at once, when a command of a sub-agent hangs, when the same line also runs in the background and ork cannot tell the two apart, or when a new version of the agent CLI starts commands or writes its session file in another way. A process that has left the tree of its command is not ended. The time limit of the round still ends all of them.
