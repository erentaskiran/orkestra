# Limits

What ork does not do, or gets wrong today. Validate every machine with `ork loop runner --check` before you leave it alone.

## Platform

- `ork loop` runs only on Linux, with `systemd --user` and `bwrap`.
- Its rounds run only with the `claude` CLI.
- It has run almost only on this repository, see [the numbers](numbers.md).
- All state is in one local SQLite database. Machines do not share it.

## Merging

- **A later merge can break a `built` promise.** ork finds that only after a merge that went through ork, and does not hold the merge back.
- **A rewritten base comes back.** When someone force-pushes the base branch while a pull request waits, the merge brings the removed commits back, because the branch still holds them. Pause the loops before you rewrite a base.
- **Resuming past a review that blocked.** `ork loop resume <L-id> --phase acceptance` or `--phase land` can merge a change whose latest review blocked it. Use `--phase review` or `--phase green` ([#494](https://github.com/erentaskiran/orkestra/issues/494)).
- **An auto-merge stays queued.** When `ork land`, run by hand, queued one on GitHub, a later review that blocks does not take it back ([#507](https://github.com/erentaskiran/orkestra/issues/507)).
- **A moved Gitea pull request.** It can merge without a trial on the base it lands on, when a person moves it or changes the job's base with `ork plan-set <job> --base <other>`. Do that only while no pull request is open (also #507).
- **A GitHub check that fails and then passes** gets a review before the merge only when GitHub still has the log of the failed job. Without a log the loop merges.

- **Scope is checked only with a brief.** Without `EDIT` and `CREATE` lines ork does not know which files belong to a task. Protected files are checked in any case.
- **Only known formats of secrets are found** in a diff, see [the sandbox](how-it-works.md#the-sandbox).

## Going on without you

A loop does not go on by itself, even after the cause is gone, when

- the sandbox check that the runner repeats after an update of `claude` fails. No loop starts until `ork loop runner --check` passes;
- the connection to the git server is cut in the middle of a transfer, twice in a row. ork knows an unreachable server, but not this;
- the git server accepts connections and does not answer for an hour;
- systemd starts nothing for more than about half an hour;
- the token file is empty or cannot be read. A token that the provider refuses is different: for that the loop waits;
- a git process that was killed left a lock file behind.

Fix the cause, then run `ork loop resume <L-id>`.

`ork loop cancel` can miss a unit that is just being started. It prints `stopped`, and the unit still runs to its end ([#483](https://github.com/erentaskiran/orkestra/issues/483)).
