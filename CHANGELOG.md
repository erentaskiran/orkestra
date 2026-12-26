# Changelog

All notable changes to this project are documented here. This file follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/). The release workflow publishes the
section for the tagged version as the GitHub release notes.

## [Unreleased]

## [0.9.0] - 2026-12-26

**A desktop window for Linux.** It shows each line of code from its birth to its proof, live, and asks you only what needs you. It leads from an empty machine to the first work. The terminal stays as it is, and everything the window does is an `ork` command.

### Upgrading

From 0.8.1: stop the runner (`systemctl --user stop ork-loop-runner.service`), update the code and start the runner again. You need to do nothing for the database: ork adds what it needs by itself, and 0.8.1 still works with it.

What you will notice:

- **The code moved to `cli/`,** the tools to `tools/`. `scripts/ork.py` still starts ork, so aliases, wrappers and units go on working. New ones should name `cli/ork.py`. (#710)
- **The live view needs `ork-read`.** The packages and the archive of this release bring it. In a git checkout on x86-64 run `blood/build.sh` once after the update; it needs Clang 16 or newer and lld. (#751, #780)
- **git 2.31 or newer** is needed. The documentation named 2.17, with which ork never worked. (#709)
- **`loop.merge_by` counts for loops that are created after the update.** An older loop goes on merging by itself. (#721)
- **Files in a folder `tests/` count as tests,** also when their name does not say so, for example `app/tests/factories.py`. With `loop.tdd` on, the round that writes the code may not change them. A loop that exists already keeps its own list. (#710)
- **Before you go back to 0.8.1,** merge or close the pull requests that wait for you with `loop.merge_by=person`: 0.8.1 does not know the setting and merges them. Then write the systemd units anew with 0.8.1 (`ork loop runner --units`). `ork loop pause --all` does not hold in 0.8.1 either: queued loops start there. Run `ork loop drain` before you go back.

### Added

- **The desktop window (x86-64),** as `.deb`, `.rpm` and `.tar.gz`; `SHA256SUMS` covers all files of the release. One line stands for now. Left of it each line of code is a string that leaves `main` and comes back when it is merged; right of it stand the works in words, first those that need you. You answer with a number, `Enter` or your own words, give a new work with one sentence, look into a work while it runs, go back in time, and stop one or all. What you give can be taken back for 8 seconds; a stop goes out at once. See docs/desktop.md. (#713, #719, #772, #780)
- **A setup** in it: system packages, Claude Code, the Claude token, Git and GitHub, the first repository, the runner and the first work. The package brings ork along, and the window installs it. (#723, #742, #772, #780)
- **`ork watch` and `ork replay`** tell what the agents do, one JSON object per line: words, calls, changed lines, tests. Known secrets are hidden. They need `ork-read`, which the packages bring; it is written in Blood, and `blood/build.sh` makes it in a checkout. See docs/events.md. (#751, #752, #767, #775)
- **`ork issue --new`** opens an issue from a text and starts the work. (#771)
- **`ork result` and `ork diff`** show what a loop changed and what proves it. When a loop merges its pull request, ork stores this record in its state folder (the diff up to 5 MiB), so it stays when git deletes the commits. Loops merged before the update, and jobs with a local merge, have no such record. (#758, #764)
- **`ork loose`** undoes each changed piece of a merged work alone and names those that no test notices. `loop.loose_check=on` lets the runner do it when nothing else waits; the default is `off`. (#768)
- **A question can have answers to choose from,** up to four, each with its cost, and the one that the agent would take. (#777)
- **`loop.merge_by=person`** leaves the merge to you, for the machine, a job or a task. ork opens the pull request, tells you when it is ready, reminds you once after `notify.wait_hours`, and does not touch it while it waits. The default stays `ork`. (#721)
- **Pause at once, and pause all:** `ork loop pause --now` ends the round and keeps the work, `--all` stops every loop until `ork loop resume --all`. (#766)
- **`ork loop end-command`** ends a command that hangs in a round; the round goes on. (#762)
- **More that a stopped loop can be allowed:** one more file with `ork loop resume --allow-file`, or only the change that the agent asks for with `--allow-change`. (#737, #763)
- **`ork loop cancel --queued` and `--since`** cancel only a loop that has not started, or has not moved since you looked. (#776)
- **Commands for programs,** which print JSON or take their text on stdin: `ork snapshot` shows all loops or one in detail, with short titles, times, limits, failing tests, findings of the reviews, and why a loop ended or nothing starts; `ork setup` what the machine still lacks; `ork loop answer` answers a loop; `ork token` tries a Claude token and stores it; `ork gh-login` logs `gh` in without a terminal. See docs/cli.md. (#711, #712, #714, #715, #716, #717, #739, #744, #753, #761, #779)
- **`ork service on|off`** turns the runner on as a systemd user service after a passed sandbox check, and off again. (#718)
- **`ork install`** keeps the ork of a package in your folder, one folder per version, and goes back to the version before when the new one does not start; `ork install --back` does so by hand. (#720, #724, #732)

### Fixed

- A loop that merged the base stopped for a secret or a marker that the base had already, and lost the merge. ork now looks only at lines that neither side has. (#778)
- On Ubuntu no round could start: the AppArmor profile that `ork setup` recommends blocked the nested sandbox. (#735)
- A loop that parked at its money limit can be given more. (#731)
- With `loop.tdd` off, the rounds have what the setup command of the job makes, such as `.venv`. (#748)
- `ork issue watch` says when pull requests that wait for you fill its places. (#740)
- A sandbox check that fails on a refused token says so, and no longer blames the agent CLI. (#743)
- Unit files keep their mode and their `ORK_` variables when `ork service on` or `ork install` writes them. (#741)

## [0.8.1] - 2026-12-24

`ork issue` is cheaper: its brief asks for the smallest result, small tests, and changes of existing tests only with a reason. The rest are repairs of what a loop leaves behind when it is killed or stopped.

### Upgrading

From 0.8.0: stop the runner (`systemctl --user stop ork-loop-runner.service`), update the code and start the runner again. The database and the systemd units stay as they are.

What you will notice:

- **A loop that parks leaves the merge queue:** when a loop parks with `conflict`, `red-suite`, `failed-ci`, `ci-missing` or `refused-5-times`, ork takes its pull request out of the merge queue of GitHub. After `ork loop resume` ork asks for the merge again, once nothing stands against it any more. A loop that was already parked with one of these reasons gets this look right after the update. (#695)
- **More answers `no`:** `ork issue` now says no to an issue that asks only for work on tests, and says how to add it as a task of your own. (#689)

### Changed

- **The brief of `ork issue` looks for the smallest result** that gives what the issue asks for. A case that the issue does not name becomes a requirement only when it is likely, or when it can lose work, merge something unproven, leak a secret, take the words of a stranger for yours or stop ork until you come. Other cases are written down as limits. (#702)
- **It opens an existing test for change only with a reason.** In 9 of our 15 runs before this, that was the only blocking finding against the first brief. (#700)
- **Its tests stay small:** no repeated cases, and one new file for the cases that the fixed test misses. (#689)
- **Fewer brief rounds are run twice for their form:** a reason or a sentence in the list of what must not change is taken as it is, and a line break in the evidence of a finished brief counts as a space. (#692)
- **Later rounds of a loop see what it has proposed already,** as far as there is room in the prompt, and are told not to propose it again. (#704)

### Fixed

- `ork loop resume --phase sync` threw away a merge conflict that you had resolved by hand. ork now keeps a copy of the files that git tracks before it drops the merge; `ork log` shows the event `sync-kept` with the command to see it (run it in the repository; `ork log -n 200` shows older events). (#703)
- ork no longer says that it wrote no comment on an issue when the comment may be there, for example after the login of `gh` changed. (#699)
- `ork verify` by hand accepts the same new test files as the loop does, and the test that the brief round fixed. (#698)
- The last check of a loop, and the review of a very large diff, get the names of changed files as they are, also names with letters such as `ü`. (#697)
- A locked entry that a step or a run leaves in your repository when it is killed while git makes a worktree no longer stops later trials. ork removes it at the next trial of the same kind in the same loop, or for a run by hand at a later run in that repository. (#688, #696)
- The start of the runner reports a trial folder as removed only when it is gone. (#686)
- After an older `ork.db` is put back, a post step no longer takes the result in a leftover folder for its own. (#683)
- When ork cannot take an auto-merge or a queue entry back, for example because the repository folder of the job is gone, it tells you once and stops trying after seven days. Until now it tried for ever. (#687)

## [0.8.0] - 2026-12-24

**From an issue to a merged pull request.** `ork issue <n>` now writes its own brief and acceptance test, has both attacked by a second agent before any code is written, asks on the issue when something is unclear, and says there how it ended. `ork issue watch` takes new issues by itself. It is still a trial for small bugs.

### Upgrading

From 0.7.5: stop the runner (`systemctl --user stop ork-loop-runner.service`), update the code and start the runner again. The database and the systemd units stay as they are.

What you will notice:

- **`ork issue` writes in public:** it comments on the issue, at most once of each kind in each loop: its questions, its reason not to work on it, and the merge. It also pushes one small ref for each issue it works on, `refs/ork/issues/<n>`, and deletes it at the end. Normal clones and fetches do not get these refs.
- **More rounds before the code:** a loop of `ork issue` may use 18 rounds instead of 12, because the brief is checked first. Tasks with a brief of your own run as before.
- **A loop of `ork issue` that 0.7.5 had queued** gets the brief, but no attack on it, and keeps 12 rounds. For both, cancel it and run `ork issue` again.
- **A setup that never worked:** a loop whose suite runs on your machine does not start when a program of the suite is not found. (#615)

### Added

- **A brief before the code:** a loop of `ork issue` starts with a round that proves the problem and writes the requirements and the acceptance test. ork runs that test twice on the present code: it has to fail both times, and for a real failed test. (#648, #654)
- **An attack on the brief:** a fresh round looks for gaps in the brief and its test and gives at least three wrong solutions; ork runs the test on each. The first findings all go back to the brief. After that only one that blocks does; the others go on as open cases, which the contract, the review and the last check have to settle. (#655, #659, #669)
- **A test that passes only sometimes** is looked for before the code: both rounds are told to run the acceptance test eight times with a right solution, each time in a new read-only copy. That finds many such tests, not all. When a loop asks a question after its brief, the message also says how to start again if the fixed test is wrong. (#672)
- **The test stays as it is:** the round that writes the code cannot change, rename or delete it. (#650)
- **Questions on the issue:** when the issue is unclear, ork asks one to three questions there. Answer in a comment; ork reads it within about ten minutes and goes on. When the issue is no work for a loop, ork writes its reason and evidence and leaves the issue open. (#663, #665)
- **A comment after the merge** names the pull request and the test that failed before and passes now. ork does not write a comment that would hold a token of a known form, a path below `/home`, in your own home folder or in ork's own folders, a mail address or your user name (from four letters, unless the files of the repository hold it already), and tells you. The pull request of such a task does not show its test command. (#657, #684)
- **One ork for each issue:** ork claims an issue at `origin` before it starts, so a second machine is refused, and neither pushes nor starts a merge once another ork has the claim. `ork issue take <n>` moves a claim by hand. (#658, #662)
- **`ork issue watch <job> on|off`** looks every ten minutes for new open issues of your own login and starts them, two at a time. It is off by default and needs `budget.daily_usd`. It also takes any open issue of yours that has the label `ork`, older ones too. An issue that another agent opens with your login is taken as well, unless it has the label `ork-found`. Read [what bounds the cost](docs/operations.md#steering-a-loop) first. (#668)

### Changed

- A loop whose start or sync met a cut connection goes on once the git server answers, however long that takes, and a merge wait does not end while the server cannot be reached. (#649)
- `ork clean`, `cleanup`, `discard`, `job-close`, `plan-set` and the end of `ork reconcile` ask GitHub, Gitea and the remote without the lock that all loops share. (#646)
- The runner takes back an auto-merge that an older ork queued on GitHub, and one that ork left there once the attempt is no longer approved. (#647)
- `ork issue` refuses an issue whose text somebody else edited, and one that a task already has under another name of the repository. (#651)
- The runner removes the folder of a post step 10 days after the step ended. Until now they stayed for ever. (#673)
- `ork preflight` refuses a local landing into a bare repository, and a blocked hand-over names `ork verify` as the way on. (#615)

### Fixed

- On Gitea ork reads its own database once more between the last answer of the server and the merge, and `ork reconcile` merges without an owed review only while the loop is still parked. (#645)
- A notification, or any other message that ork keeps trying to send, can no longer stop all others after about fifty failed tries. (#665)
- The event of `ork loop resume` names the phase in which the loop goes on. (#665)
- A merge conflict that git's `rerere` had already resolved no longer counts as a failed merge in the step that brings the base into a branch. (#670)
- A trial folder that holds a locked directory no longer stops the next trial after a step was killed, and read-only copies that a round leaves behind are removed with its cache. (#671, #672)

## [0.7.5] - 2026-12-24

A blocking review finding stands when the command that proves it could not run, for example in projects that need a virtual environment or `node_modules`. Loops go on by themselves after more kinds of outages, and one loop that waits for GitHub no longer holds the others. `ork issue <n>` is new, as a trial.

### Upgrading

From 0.7.4: stop the runner (`systemctl --user stop ork-loop-runner.service`), update the code and start the runner again. The database and the systemd units stay as they are.

**Does your job have a setup command (`ork plan-set <job> --setup`)?** Then update soon: 0.7.4 and older could merge past a blocking finding of the review, see #626 below. This command lists the loops in which ork dismissed a finding; look at their pull requests again:

```bash
ork log -n 100000 | grep -E 'step proofs .* [1-9][0-9]* proof\(s\) dismissed'
```

What you will notice:

- **A missing agent token:** while the file of `loop.auth_token_file` is missing, empty or unreadable, loops wait and go on within about an hour after you repaired it. Before, they parked. (#625)
- **`ork loop resume --phase acceptance`:** it is refused while the last review of the commit says block, also when a judge round overruled the block. `--phase land` says and records that you override it, once `ork verify <attempt>` has passed after the block. (#621)
- **`watchdog.wake`:** ork ends this command after six hours, and `notify.cmd` after 60 seconds. Before, they had no limit. (#619, #636)

### Added

- `ork issue <n>` takes an open GitHub issue into the loop queue without a brief, and `ork issue show <n>` prints what became of it. **This is a trial for small bugs:** it takes only issues that were opened by the login of your `gh`, needs a job that lands with GitHub pull requests and has a suite, and merges like every other loop. A closed or edited issue neither starts nor merges. (#620, #631, #632)

### Changed

- While `notify.cmd` fails, notifications wait and arrive in one message when it works again, and `ork loops` says that notifications do not work. (#619)
- Every call to GitHub and every git command that talks to the remote has a time limit, so a server that accepts the connection and stays silent no longer holds a loop. After a merge command that failed or was cut off, ork reads the pull request before it calls it not merged. (#622)
- `ork land`, `ork reconcile` and the merge of a loop ask GitHub or Gitea without the lock that all loops and commands share, so other loops and commands go on while the server is silent. They still wait during the GitHub merge call itself, about two minutes at most, and while `ork reconcile` cleans up at its end. Directly before a merge on GitHub ork compares again what a command may have changed meanwhile. (#633)
- A local merge is made in a temporary worktree, where your git hooks run, and your checkout then only moves forward to it. A program that is installed only in your checkout is not there: a hook that needs it fails, and the loop parks with its text. (#614)

### Fixed

- The commands of review findings and contract criteria run after the setup command of the job. Before, `.venv` or `node_modules` was missing there, the command failed, and ork dismissed the finding as not proven: the loop could merge past it. A finding now also stands when its command times out, is killed or, as far as ork can see it in the output, does not find its program or its Python module; `docs/limits.md` names what it cannot see. (#626, #637)
- A `pre-merge-commit` or `commit-msg` hook that refuses a local merge no longer leaves a half-made merge in your checkout. (#614)
- With `commit.gpgsign=true` every trial merge failed and was reported as a conflict. ork does not sign the trial merge any more, and calls only a real conflict a conflict; otherwise it shows what git said, and the attempt stays approved. (#616)
- A contract whose test command cannot start on your machine, such as `python -m pytest` where only `pytest` is installed, is written again before any work starts. Before, the loop parked after the work was done. (#623)
- The dossier of a task with a very long title is written; the title is cut only in the file name. (#617)

## [0.7.4] - 2026-12-23

The quick start of the README now ends in a merge, and a live test runs its commands before each release. ork finds more setup faults before a loop costs money, says why a loop stopped, and waits instead of stopping when GitHub or your own checkout is not ready.

### Upgrading

From 0.7.3: stop the runner (`systemctl --user stop ork-loop-runner.service`), update the code and start the runner again. The database gets one new, empty table by itself. The systemd units stay as they are, unless you use an `ORK_STATE` of your own.

What you will notice:

- **`ork land`:** it now exits 1 when it did not merge because a new trial or another base is needed. Before, it exited 0 on GitHub. Waiting for checks still exits 0. (#578)
- **Local landing:** a loop that finds your checkout on another branch or with uncommitted files waits and tells you, instead of parking. (#591)
- **Programs only in your shell:** a loop whose suite or `ACCEPT` starts with a program that is not on `loop.step_path`, such as `pytest` from an activated virtual environment, does not start. Before, it failed after the first paid rounds. With `loop.trial_suite=ci` only `ACCEPT` is looked at. (#587)
- **An `ORK_STATE` of your own:** the names of the runner and notify services now have a tag. Install the units again with the command that `ork loop runner --units` prints last; it also removes the old service. (#224)

### Added

- `ork heavy -- <command>` runs your own suite or that of an agent session in the queue of the loops, with their memory limit. (#343)
- Live scenario S4 runs the quick start commands of the README with the real `claude` CLI, and fails when no merge comes out. (#592)

### Changed

- `ork loop show` prints why a loop is parked or waits for its merge, `ork loops` the short reason, and the runner one line when a loop parks. (#588)
- `ork preflight` and `ork brief-check` warn when a command starts with a program that a loop does not find. (#587)
- `install.sh` looks for what `ork loop` needs and names the next step. `--uninstall` exits 0 and names what it leaves, with the command that removes it. (#585)
- `ork loop resume --phase acceptance` is also refused after a block that a person recorded with `ork review`; `--phase land` says and records what it overrides, once `ork verify <attempt>` has passed after the block. A running or paused loop does not land past such a block. (#576)
- A loop that has merged ends as `done` without its lessons when it reaches a limit or its last round fails. Before, it parked. (#593)
- `ork loop cancel` names the pull request that it leaves open, and a full disk names `ork clean`. (#593)
- Ctrl-C ends a working runner with one line and exit code 130 instead of a traceback. (#597)

### Fixed

- A task without a brief can merge: `green` may write its tests, and the review is told to judge them. Before, every such loop with a test parked. (#589)
- A forge that answers with 429 (too many requests), a lost answer after a pull request was opened, and an HTML page instead of an answer make a loop wait or go on. Before, it parked. (#577, #594)
- A pull request that somebody merged into another branch does not count as merged until that merge is in the base of the job. (#598)
- A local merge no longer overwrites an ignored file of your checkout, such as `.env`; it waits and names the file. (#584)
- `ork loop runner --check` no longer fails on a machine whose home directory has a long path, and shows what the agent CLI said when a round gave no result. (#595)
- `ork verify` by hand checks both names of a renamed file. (#596)
- File names with spaces or letters such as `ü` are read as they are. (#599, #608)
- `ork loop cancel` waits up to two seconds for work that is just being started, and says `stopped` only when systemd stopped it. (#483)
- `ork plan-new` with a wrong `--repo` makes no job. (#586)
- With a GitHub merge queue, `ork reconcile` records a skipped review once. (#578)

## [0.7.3] - 2026-12-23

Every way of merging now ends in one check that reads the facts again directly before the merge, and a test tries each way with each fact out of date. `ork loop resume` no longer goes past a missing review in silence.

### Upgrading

From 0.7.2: stop the runner (`systemctl --user stop ork-loop-runner.service`), update the code and start the runner again. The database and the systemd units stay as they are.

What you will notice:

- **Landing by hand:** `ork land` and `ork reconcile` now do not merge when the base, a check, the pull request, the approval or a setting of the job changed since the trial. They name what changed. The attempt stays as it is, and on GitHub `ork land` still exits 0, as when it waits for checks. For a new trial run `ork reconcile` on GitHub, and `ork land` again on Gitea and for local landing. Each merge takes about 2 or 3 seconds longer. (#565)
- **Local landing:** when the base moved during the trial, ork no longer merges and reports it afterwards; it does not merge. (#565)
- **Resuming:** `ork loop resume --phase acceptance` is also refused for a verified head that no review has seen, and while a review of a rerun check is due. (#537, #564)

### Changed

- `ork loop resume` treats two more cases like a review that blocked, a head that no review has seen and a review that is due after a rerun of failed checks: `--phase acceptance` is refused, and `--phase land` says and records what it overrides. (#537, #564)
- `ork reconcile` leaves a pull request to its loop while the loop still owes the review of a check that failed and passed on the rerun. For a parked loop it merges as before and says which review did not happen. (#558)
- `ork loop runner --check` starts no model round once a probe without a model has failed. (#563)
- More texts of a cut TLS connection count as a network error. A full quota, a read-only disk or no memory no longer do. (#562)

### Fixed

- Before a merge, ork reads the checks, the base, the pull request, the approval and the job's settings again on every way: loop, `ork land`, `ork reconcile`, GitHub, Gitea and local. (#565)
- A loop that waits for the provider no longer parks with `loop-error`, or waits in silence, when the clock of the machine was set back. (#559)
- The error of a broken quick check names the time limit that ended it, and the first failed rounds of the sandbox check are notified also after a failed setup. (#549, #563)

## [0.7.2] - 2026-12-23

Loops go on by themselves after more kinds of trouble: a cut connection, a long systemd outage, a missing token file, a sandbox check that failed once. ork merges no attempt that was made from a commit taken out of the base, and passes a review that blocked only with your recorded decision. A job can name a fast check, such as a linter, that runs before the tests.

### Upgrading

From 0.7.1: stop the runner (`systemctl --user stop ork-loop-runner.service`), update the code and start the runner again. The database and the systemd units stay as they are.

What you will notice:

- **Landing by hand:** `ork land` no longer asks GitHub for an auto-merge. When GitHub refuses the merge, it exits 1 and the pull request stays open; run `ork reconcile` later. `ork reconcile` names pull requests that an older ork queued. (#507)
- **Resuming:** `ork loop resume --phase acceptance` is refused after a review that blocked. (#494)
- **Token file:** an empty or missing one no longer parks a loop within minutes. The queue waits, and the first notification comes after `notify.wait_hours` (2 hours by default). (#548)
- **A base that people rebase:** loops that stand on a commit which is gone from it now park. (#556)

### Added

- `loop.quick_check`: a fast command of the job, such as a linter. `green` rounds are told to run it, and `verify` runs it before the tests and sends findings back at once. It cannot change files. Unset by default. (#549)

### Changed

- The notification of a parked loop says why it parked: the question, the error, the finding or the limit. (#544)
- While `loop.auth_token_file` is empty, missing or not readable, loops wait and go on within an hour after it is right. Before, each loop parked. (#548)
- When the sandbox check that follows an update of `claude` fails, the runner repeats it about once an hour until it passes. Before, nothing started until you ran `ork loop runner --check`. (#543)
- A connection to the forge that is cut counts as a network error: the loop tries again. A git transfer over HTTP that moves no byte for 5 minutes ends. Set `GIT_HTTP_LOW_SPEED_TIME` and `GIT_HTTP_LOW_SPEED_LIMIT` for the runner to change that. (#542)
- After a time in which systemd started no units, parked loops resume by themselves, however long it was. (#545)
- `ork loop resume --phase land` after a review that blocked says and records that it overrides the block. (#494)

### Fixed

- ork merges no attempt whose base commit was taken out of the base branch, on any way of landing. Before, the merge brought the commit back. A branch into which an agent itself merged such a commit is not recognised. (#556)
- On Gitea, ork refuses a pull request that goes into another base than that of its job, as on GitHub. With a GitHub merge queue it no longer reports a queued pull request as merged. (#507)
- The notification of a park is no longer lost when systemd starts no units for more than about half an hour. (#541)
- `ork loop runner --check` no longer fails when the small model only claims that a write succeeded and the disk proves that nothing was written. (#540)

## [0.7.1] - 2026-12-23

A refused agent token, or a login of `gh` or git that ends while a loop lands, no longer parks the loop within minutes: it waits, tells you why, and goes on when you have fixed it. Built promises are checked again after later merges, and one that no longer holds is shown as `broken`. A GitHub check that failed and passed on the rerun now gets a review before the merge.

### Upgrading

From 0.7.0: stop the runner (`systemctl --user stop ork-loop-runner.service`), update the code and start the runner again. The database and the systemd units stay as they are. From an older version, do the steps under 0.7.0 as well.

What you will notice:

- **Specs:** the runner now runs the proofs of built promises that had a later merge, one at a time, and starts one only while no loop needs the place. A loop that needs it later waits until that check has ended. This costs machine time but no tokens. A promise that broke long ago can show up as `broken`. (#432)
- **Memory:** entries of `lessons.md` and `reviewer.md` that you accepted now reach the round prompts. Look at them with `ork memory list`, and take back what should not count with `ork memory reject <id>`. (#168)
- **Briefs:** `ork brief-check` refuses a `NOT IN THIS TASK:` line below a title that closes its issue (`#<n>: ...`). (#503)
- **Scripts:** `ork decide --by` takes only `user`, `orkestra` or `orkestra (<mode>)`. Any command can now end with exit 65 when `ork.db` is damaged, not only the runner. (#405, #434)

### Added

- `ork spec recheck [<repo>]` runs the proofs of built promises that had a later merge again at the newest base, and exits 1 when one is broken. The runner does this by itself. A promise is `broken` when its proof fails twice there and still passes at the commit where it last passed. `ork spec show` and `ork spec gaps` name that range, and you get one notification per repository and commit. When a proof cannot run, the promise stays `built` and `ork spec show` gives the reason. No merge is held back. (#432)
- `ork land` and `ork reconcile` say how many built promises are not checked since the last merge, and `ork brief-check` warns when `EDIT` matches a file that the proof of a built promise names. (#432)
- `NOT IN THIS TASK: <what>` lines in a brief tell every round, also acceptance, what the task leaves out on purpose. A line added after the contract counts only after a new contract round. (#503)
- Accepted memory entries go into the prompts of later rounds, newest first, at most about 3000 tokens per file. `ork memory reject` now also takes an accepted entry back. (#168)

### Changed

- When failed GitHub checks pass on the loop's one rerun, a review reads their log before the merge, and a pass leads back to landing without another acceptance. When GitHub has no log of the failed job, the loop merges as before. (#484)
- When the provider refuses the agent token as expired or revoked, the loop waits in `waiting:provider` without a time limit, and goes on within an hour after you put a new token into `loop.auth_token_file`. (#522)
- When the login of `gh` or git has ended, or GitHub answers with HTTP 500, a loop that lands waits in `waiting:merge` and tries again, as it did for other outages and rate limits. It still parks after `loop.merge_wait_max_h`. A `start` or `sync` step that fails because the login ended still parks the loop, which now resumes by itself like after a network failure, at most five times. (#524)
- The notification of a long provider or merge wait says what the loop waits for. A refused token and an outage have a notification each. (#522, #524, #535)
- A command that meets a damaged `ork.db` prints the restore steps and ends with exit 65. (#434)
- A promise proof that runs longer than 10 minutes in `ork brief-check` is stopped and counts as failing there. (#432)
- When a `green` round changed nothing and `verify` finds the same again, the loop repeats `verify` instead of paying for another `green` round, unless the next `green` round would run on the stronger model (`loop.escalate_model`), or someone wrote a note or changed a setting or the task in between or a judge ruled. It parks at `loop.max_rounds` as before, and the notification now names the findings. (#526)
- Rounds know that a process they start ends with its Bash call, and contracts no longer ask for a whole test file when a class or a test is enough. (#356)

### Fixed

- ork refuses to merge a GitHub pull request that goes into another base than that of its job, and names both. Before, it could merge without a trial there. Gitea is not covered yet. (#507)
- New names in `loop.ci.expect` (`ork loop resume --set`) also hold for a land step that is already running. On Gitea, an unreadable pull request no longer starts the time of `loop.ci.missing_min` anew. (#424)
- One very long line in a failed test run no longer hides the failure from the next `green` round: the output of `ACCEPT`, the suite and proofs is cut to 20000 characters each, and this cut keeps the name and the end of each failure shown. A traceback is still cut after 40 lines. (#529)
- A round that uses the Write tool in its own temporary directory no longer loses its result. Writes to the worktree in a read-only round are still refused. (#527)
- `ork spec keep` and `ork spec accept` no longer leave two promises in force that replace each other over several steps. (#376)
- ork works on the right repository when a git hook or `git rebase --exec` starts it. (#376)
- Git's background maintenance no longer removes a worktree that ork is just creating. (#518)
- Two runner checks at the same time no longer disturb each other. (#502)
- `ork preflight` names a base branch that does not exist, and `install.sh` checks the version of git instead of its help text. (#434)

## [0.7.0] - 2026-12-23

Loops merge sooner and stop less often. The checks of the pull request can take the place of the test suite on your machine, a green round gets the log when those checks stay red, and a loop that parked because of an outage goes on by itself. This release also gives every round and step a memory limit, starts no loop by itself after you restore a copy of `ork.db`, and does not merge a head that the loop's latest review has blocked. The code now lies in folders by topic.

### Upgrading

Steps 1 to 4 in this order. Without the loop service, only step 2 applies. From 0.5.0, do the steps under 0.6.0 as well.

1. Before you update the code, run `ork loop drain`, pause every running or waiting loop (`ork loop pause <L-id>`) and wait until no round or step runs. Then stop the runner: `systemctl --user stop ork-loop-runner.service`. All modules have moved, so an old runner must not run on the new code.
2. Copy `~/.local/state/orkestra/ork.db*` to another folder, then update the code. `ork.db` stays in place and is used as it is; coming from 0.5.0, the first command upgrades it. The path `scripts/ork.py`, the commands and the systemd units are the same as in 0.6.0.
3. Look at the parked loops in `ork loops`. A loop that parked in 0.6.0 because a unit was lost twice, a provider limit lasted too long, or the network failed in a `start` or `sync` step can now resume by itself. Cancel those that must not go on (`ork loop cancel <L-id>`). (#119)
4. Start the runner (`systemctl --user start ork-loop-runner.service`), resume the loops you paused, then run `ork loop drain --off`.

What you will notice:

- **Memory:** each round, step and command of a step may use 25% of the machine's memory and no swap. If your suite needs more, set `loop.unit_memory_max` (such as `8G`, or `none`) with `ork config-set`, or on the job; for a loop that exists, use `ork loop resume <L-id> --set loop.unit_memory_max=8G`. With systemd older than 253, one process over the limit ends the whole unit. (#455)
- **Model:** a loop made by 0.7.0 runs `green` on the model of its task (`ork task-add --model`) when no setting names `loop.implementer.model`. Loops that exist, also queued ones, keep their model. A task with `--model opus` now costs what Opus costs. (#400)
- **`waiting:brief-check`:** a queued loop whose brief or `ACCEPT` changed after its last passing brief-check does not start. Run `ork brief-check <job> <n>`. (#426)
- **`request-gap`:** a loop parks with this reason when every criterion is met but the result misses something you asked for. Answer with `ork loop say <L-id> "<note>" --by user`, then resume it. A note does not change the contract; if that has to change, resume with `--phase contract`. (#242)
- **Briefs:** `ork brief-check` now refuses an `ALLOW:` line that allows nothing, and a stored brief file that was edited by hand. (#450, #426)
- **Red checks:** when the checks of a GitHub pull request stay red after one rerun, the loop starts a `green` round, which costs tokens, instead of parking at once. (#463)
- **Restored copies:** when you put back a daily copy made by 0.7.0, the runner drains the queue and pauses the loops of the copy. Copies made by 0.6.0 do not have the mark for this: with one of those, run `ork loop drain` and pause its loops yourself before you start the runner. Its old notifications and issue comments can be sent again, and its claim checks can start. (#413)
- **Scripts that read `ork loops --json`:** `flags` can now also hold `waiting:brief-check` and, in brackets, the limit that refused a start. (#426, #433)

To leave the suite to the checks of a GitHub pull request, set both keys on the job before you queue its loops: `ork plan-set <job> --loop loop.trial_suite=ci --loop 'loop.ci.expect=<name>;<name>'`. The named checks must run the whole suite on the merge commit of a `pull_request` event, which `actions/checkout` takes by default. ork cannot see whether they do. The base branch must also never be force-pushed. If your CI does less, or your base branch can be force-pushed, keep the default `always`.

### Added

- `loop.trial_suite` (default `always`) says where the suite runs before a merge into a GitHub repository. With `moved`, the trial merge before the push leaves out `SETUP` and the suite, and the checks named in `loop.ci.expect` prove the merge. With `ci`, `verify` leaves the suite to these checks too and still runs `ACCEPT` and all other checks. The suite still runs locally when the base moved, a named check was skipped, the pull request changes `.github/`, or its branch also has a pull request, open or closed, into another base. When a named check never appears, the loop parks as `ci-missing`. (#342, #457, #508)
- `loop.unit_memory_max` (default `25%`) limits the memory of each round, step and step command. A command that the kernel killed for memory fails its step with a message that names the limit, and does not count as a failing test. `ork loop resume --set` changes the key. (#455)
- A loop that parked because of an outage resumes by itself, at most five times, after 10 minutes to 16 hours, once another unit has run well. This covers lost units, long provider limits, and network failures in `start` and `sync`, also when git uses ssh. It also covers a `loop-error` from a locked database or a `systemctl` call that timed out. You get one notification each time. (#119, #198)
- A `green` round gets an excerpt of the logs of pull request checks that stay red after one rerun, without tokens and home paths. When it changes nothing, or no round is left, the loop parks as `failed-ci`. (#463)
- After a daily copy of `ork.db` was put back, the runner starts none of its loops: it drains the queue, pauses the loops and tells you what to do. (#413)
- A suite failure that went away on the next run is put before the next review, which must say whether the change can cause it. (#482)
- `ork loops` names the limit behind `waiting:admission` with the measured value. When only queued loops wait for longer than `notify.wait_hours`, you get one notification. (#433)
- The runner reports units that systemd does not start and calls `notify.cmd` itself for it. A loop that parks with `loop-error` now sends a notification too. (#119, #397)
- Every setting that must be a number refuses a value that is not one, in `ork config-set`, `ork plan-set`, `ork task-set` and `--set`. Values that are already stored still load. (#498)

### Changed

- When several loops of one repository wait to merge, only the next one runs its trial, because each merge makes the other trials useless. (#481)
- Loops on Gitea no longer run a second trial after the checks are green, unless the base moved. (#451)
- `proofs` steps no longer wait for a place under `loop.max_heavy`. (#447)
- Outside the model, a loop now takes a median of 7 minutes instead of 60. This was measured on this repository's own loops. The machine was busier in the first period, and the later loops used `loop.trial_suite=ci`, so expect less with the default. (#344)
- When no setting names `loop.implementer.model`, `green` rounds use the model of the task. (#400)
- A commit made by a loop has the title of its task as subject, and `L<id> u<n> <role>` in the body. (#420)
- An acceptance that finds a gap in the request while every criterion is met parks the loop as `request-gap`, because no `green` round can change the contract. An acceptance must judge every criterion exactly once. (#242)
- A queued loop whose brief or `ACCEPT` changed after its last passing brief-check waits for a new one. A stored brief file that was edited by hand is refused until you store it with `ork task-add`. (#426)
- A verify message about an added skip, suppression or tripwire names the `ALLOW:` line that permits it. (#450)
- Provider errors of the 5xx kind and failed connections make a loop wait and try again, as rate limits do. (#459)
- Rounds may read `scripts/ork.py` with Bash; only starting `ork` stays denied. (#190)
- `ork` starts faster, because it builds only the parser of the chosen command. (#456)
- For contributors: the code of `scripts/ork.py` and `scripts/orkloop/` lies in folders by topic, and `scripts/ork.py` is only the entry. A test of `scripts/orkloop/<folder>/<module>.py` is in `tests/<folder>/test_<module>.py`, and shared helpers are in `tests/harness.py`. A test keeps the map in `scripts/orkloop/__init__.py`, the sizes and the import rules. (#169, #464)
- For contributors: tests fork loop steps and test doubles instead of starting Python, each test class has a limit on `ork` calls and new processes, the suite runner names skipped tests, and CI runs six shards per Python version. (#344, #441, #452, #458, #461, #462, #469, #480)
- For contributors: tests that depended on timing are fixed, and damage in the WAL and failing daily copies have tests. (#381, #394, #428, #485)
- For contributors: `scripts/orkloop/attempt/setup.py` is now `prepare.py`, because the old name matched `loop.protected_globs` and no loop could change it. (#496)

### Fixed

- ork no longer merges a head that the loop's latest review or acceptance did not pass. The attempt loses its approval, `ork land` refuses it and says why, `ork reconcile` leaves its pull request open, and the next pass approves it again. (#487)
- Repairs of a loop with an open pull request: `ork loop resume` retries a failed step only in the phase that step belongs to, a block after `ork loop resume --phase review` no longer ends in a refused verify, and `ork reconcile` settles a pull request that a person merged during the repair. `ork verify --brief` reports a path that is not a file. (#375)
- A unit whose systemd start job still waits is no longer taken for lost. (#397)
- An automatic runner check that did not finish, or that a provider limit or outage stopped, repeats every hour; before, the runner started nothing until you ran it by hand. (#119)
- Two processes that upgrade `ork.db` at the same time both succeed. (#435)
- `ork task-add` refuses the number of a task that a loop proposed and that still waits for your answer. (#398)
- Every way to set a time limit refuses a value that the runner cannot use, such as `nan`, a negative number or more than a year. (#322)
- Test output that is not UTF-8 no longer crashes `ork brief-check` and `ork verify`. (#380)
- A broken character (a lone surrogate) in a round's result no longer parks the loop for good. (#258)
- A round no longer fails because it was refused to read its own stored tool output. (#468)
- With TDD, a line that the contract or the brief already shows no longer counts as a leaked hidden test. (#437)
- A failing promise proof that prints a line starting with `bwrap:` starts a `green` round, and is no longer taken for a sandbox that did not start. (#388)
- A second stop signal no longer leaves a proof running, and `ork reconcile` names a job that it could not settle before it starts the proofs. (#430, #449)
- A stop signal that arrives just before `ork` waits for a proof at a merge commit ends the wait within a second; before, `ork` could wait until the proof ended. Output of such a proof that is not UTF-8 no longer leaves the promise unproven. (#474)
- An acceptance that calls the request met while a criterion is open no longer leads to a merge. `not met` starts a `green` round. `cannot tell` gets one more acceptance round on the same commit, with the brief and what was missing; when the criterion is still open after that, the loop parks as `cannot-tell`. (#499)
- One queued task that the runner cannot read parks only its own loop and no longer stops the runner. (#500)
- A restored daily copy made by 0.7.0 also sends no old notifications or issue comments and starts no claim checks until `ork loop drain --off`. (#500)
- Commands of the contract can write temporary files: their `TMPDIR` is now the sandbox's own `/tmp`, so `mktemp` works. (#497)

## [0.6.0] - 2026-12-22

Specs and promises: approve the outcomes a repository owes its users, tie tasks to them with proof commands, and see a promise as `built` only after its proof failed on the base and passed on the merged result. This release also makes daily checked copies of `ork.db`, stops the runner on a damaged one, limits the load that loops put on the machine, and closes gaps in brief checks, verify, landing and waits.

### Upgrading

Steps 1 to 7 in this order. Without the loop service, skip steps 1, 3, 4 and 7.

1. Before you update the code, pause each loop that has a running round or step (`ork loop pause <L-id>`) and wait until that has finished. Then stop the runner: `systemctl --user stop ork-loop-runner.service`.
2. Copy `~/.local/state/orkestra/ork.db*` to another folder, then update the code. The first command of 0.6.0 upgrades the database in place; run one alone first (`ork loops`), before you start several.
3. Run `ork loop runner --units`, replace both unit files with its output and run `systemctl --user daemon-reload`. Without the new line `RestartPreventExitStatus=65`, systemd restarts the runner on a damaged database without end.
4. Run `ork loop runner --check`. It now also needs `socat` and checks the length of the round `TMPDIR`. A passed check of 0.5.0 still counts, so nothing reminds you.
5. Set `loop.test_globs` and `loop.protected_globs` on the job (`ork plan-set <job> --loop`). Values that 0.5.0 stored on a task are ignored without a message.
6. In briefs, write `**` where `EDIT` or `CREATE` must match across directories: `*` no longer crosses `/`. Then run `ork brief-check` again for every task that is not queued yet; `ork loop enqueue`, `ork loop start` and `ork dispatch` refuse a task with a brief until you do. Queued loops start without it. To change the brief of a queued task, cancel its loop first.
7. Start the runner: `systemctl --user start ork-loop-runner.service`. A loop that was waiting for a provider or a merge can park at once, because the time the runner was off for the upgrade still counts; `ork loop resume <L-id>` continues it, as it does the loops you paused.
8. A loop that already passed its trial merge in 0.5.0 runs one more trial before it merges. (#415)
9. Pass `--by user` to `ork decide` and `ork loop say` for the user's own words. Without it, both now record the orchestrator.

### Added

- Specs and promises: `ork spec` (`new`, `add`, `drop`, `accept`, `keep`, `approve`, `show`) stores outcomes whose text never changes and that count only after approval with a code. `ork task-add --covers` ties a task to them with a proof command, `part` or `manual`. (#362, #363)
- A promise is `built` only when its proof failed on the base (`ork brief-check`), passed on the head (`ork verify`) and passed on the merge result (`ork land`, `ork reconcile`), each time alone in a fresh worktree; loops do the same. Later tasks do not run it again, so keep every proof test in each job's `SUITE`. (#364, #365, #366, #385)
- `ork spec gaps` lists the open promises, says how many of the last 20 merges were for a promise, and exits 1 while one is open. `ork status` and `ork close` print a summary line for repositories with specs. (#367)
- `ork reconcile` settles every job before it runs proofs that are still owed at a merge commit, and stops such a proof after 30 minutes. (#418)
- The runner makes one checked copy of `ork.db` per day, `<state>/backup/ork-<date>.db`, and keeps the newest 14. A failed copy never replaces a good one, and other files in the folder stay. (#389)
- The runner checks `ork.db` before it starts work. On damage it exits with code `65`, stays stopped, sends one notification and prints restore steps, which begin with stopping the runner. A mere read error does not count as damage. (#390, #393, #404, #410, #425)
- `loop.ci.expect` names checks that must appear on the pull request before `ork land` or a loop merges. A loop that misses one for `loop.ci.missing_min` minutes (default `60`) parks as `ci-missing`; `ork loop resume --set` changes both keys. (#245)
- `admission.cpu_weight` (default `20`) gives other work on the machine priority over loops when the CPU is busy; `admission.cpus` (default `unset`) caps the loops at a number of cores. Both take effect while the runner runs. (#338)
- Loop `verify` fails when `green` adds test-gaming patterns, lint or type suppressions (`# noqa`, `type: ignore`) in Python files, or skipped tests. A brief line `ALLOW: <id> <path>` permits one; the id is `suppression`, `skip` or the reported `TW<n>`. (#237)
- `ork brief-check` warns about tests outside `EDIT` that use names defined in the `EDIT` files or listed on a `CHANGES:` line of the brief. (#240)
- `ork loop show` prints the git commit of the runner that ran each unit (`runner_build` in `--json`); `runner-start` events record it too. (#234)

### Changed

- `ork loop enqueue` and `ork loop start` refuse a task with nothing to verify, and a task whose brief has no passing `ork brief-check`, no `EDIT` or `CREATE` path, or more than half of `loop.context_budget`. (#126)
- A passing `ork brief-check` counts only for the `ACCEPT`, `SUITE`, `SETUP` and check settings it saw; after a change, run it again. `ork task-add` refuses a new `ACCEPT` while the task has live work. (#360, #368)
- A loop keeps the `SUITE` and `SETUP` it was created with when the job's change. To give it the new ones, run `ork brief-check`, then `ork loop resume <L-id> --take-job-suite`. (#368)
- Loops made by 0.5.0 keep the `SUITE` and `SETUP` that their job has when you upgrade: a later `ork plan-set` no longer changes them. `ork verify`, `ork land` and `ork reconcile` by hand use the values of the attempt's loop until that loop is done or cancelled, then the job's. (#415)
- Steps that run a suite take turns: `loop.max_heavy` (default `1`, `none` for no limit) is how many run at once over all loops. The trial merge is now a `trial` step of its own, so a loop's `land` steps run no suite. (#340, #341)
- When a provider limit names a reset time, no loop starts an agent round before it, and the wait does not count toward `loop.provider_wait_max_h`. Before, loops retried until they parked. (#246)
- `ork decide` and `ork loop say` record the orchestrator (`orkestra`) as author unless you pass `--by user`, so prompts, claim redaction and `Decided for you` no longer take its words for the user's. (#249)
- `loop.protected_globs` now covers lint, type-checker, coverage and git-hook configs by default. It and `loop.test_globs` can no longer be set per task, and Bash in `green` rounds cannot write to protected directories. (#238)
- `ork brief-check` refuses protected `EDIT` or `CREATE` paths unless the brief has an `ALLOW-PROTECTED: <reason>` line, and an `ACCEPT` that reads commit or PR text. It warns when a round's Bash rules deny `ACCEPT` or `SUITE`. (#241)
- `ork land` ends the default PR text with `Fixes #<n>` when the task title starts with `#<n>:`, so the merge closes the issue. (#286)
- Agents' reports about orkestra itself are kept as `staged-self` claims while `loop.self_repo` is unset, instead of refused. Once three loops report the same problem, you get a notification with a redacted issue text. (#248)
- `memory.max_lines` only limits what `lessons.md` and `reviewer.md` show; entries over the limit are no longer moved to the archive. (#168)
- Rounds are told to run only the tests they need, one command after another, and never the job's whole suite. (#339)
- The `/orkestra` skill documents specs, loops and the recovery of a damaged `ork.db`, and names Sonnet 5.6 and Opus 5.6 as default models. (#412, #425)
- For contributors: `scripts/junit_unittest.py` runs the suite by class and in shards, tests fork `ork.py` instead of starting it cold, and CI runs three shards per Python version. (#124, #332, #333, #344)
- For contributors: `ruff.toml` and `scripts/ratchet.py` (not run in CI yet), tests that skip where a sandbox denies `AF_UNIX` sockets, and two flaky tests fixed. (#251, #285, #296, #353)

### Fixed

- After a failed verify, a `verified`, `approved` or `pr_open` attempt goes back to `live`, so it cannot land without a new verify and review. `ork verify --brief` refuses a file that differs from the stored brief. (#361)
- A loop that parked because CI was red can be repaired with `ork loop resume <L-id> --phase green`, and the repair lands on the same PR; before, the `verify` after the repair was refused. If a repair from 0.5.0 still parks on that refusal, run `ork loop resume <L-id>`. (#375)
- A discarded or superseded attempt that was cleaned no longer counts as merged, so tasks that wait for it with `--after` do not start too early. (#371)
- Loop `verify` no longer passes when no test ran, or when visible tests fail and the loop has no baseline. (#235, #321)
- The baseline at loop start runs after `SETUP`, and a failing `SETUP` fails the start step. Tests that were already skipped on the base no longer fail `verify`. (#255, #256)
- Time while the host sleeps or the runner is off no longer counts toward `loop.merge_wait_max_h` and `loop.provider_wait_max_h`. (#244)
- `ork loop runner --check` reports a missing `socat`, names the AppArmor limit on user namespaces when `bwrap` fails, and shows the error from `err.log` when a probe round gives no result. (#283)
- `ork loop runner --check` and the start of a round refuse a round `TMPDIR` that is too long for the agent CLI's socket path (108 bytes); before, every Bash call in the round failed. (#299)
- `ORK_HIDDEN` and `ORK_AGENT_CACHE` are refused at places where rounds could read hidden tests or lose their cache: in the state or sessions directory, a worktree or the git directory; `ORK_HIDDEN` also inside `loop.step_ro_paths`. (#302)
- `git worktree` calls of `ork` and of trial cleanup take the repository lock, so loops that start in parallel no longer break each other's new worktree. (#295, #314)
- `ork clean`, `ork cleanup` and `ork reconcile` keep the worktree of an attempt whose loop is live. A loop whose worktree is gone parks as `worktree-missing`, not `git-tamper`. (#270)
- A failing `systemctl --user show` no longer marks a running unit as `lost`, which started the same step a second time beside it. (#337)
- `sync` parks as `git-tamper` when the worktree head moved, and retries a merge that failed without conflicts, instead of starting a `green` round with nothing to resolve. (#298)
- `verify` no longer takes a `=======` heading underline in Markdown or reStructuredText for a conflict marker. (#297)
- A review whose verdict disagrees with its blocking findings is rejected as invalid, and every reader derives the verdict from the findings that are still open. (#236)
- Contract commands name the base as `{base}`, which `ork` replaces with the loop's base commit. A contract that uses the base branch name, which can be a stale local branch, is rejected. (#221)
- With TDD, `cmd` criteria that name `git status` or `git diff` without backticks count as file-scope checks, and `test` or `output` criteria with such a command are rejected. (#301)
- A failed round whose text merely quotes a sandbox error no longer parks the loop as `no-sandbox`. (#300)
- `*` in the `EDIT` and `CREATE` globs of a brief no longer crosses `/`; use `**` to match across directories. (#239)
- `ork loop resume --set` refuses a key given twice and time limits under one second. (#261, #262)
- Archived dossiers carry the loop id (`L<id>`) in their name, so a second run of a task no longer overwrites the first one's. (#303)

## [0.5.0] - 2026-12-10

Hardening release for `ork loop` covering automatic conflict resolution, CI flake recovery, deterministic sandbox probing, stricter isolation, admission and status reliability, and claim automation.

### Added

- Automatic base synchronization (`sync` step) when a landing pull request conflicts with the updated base or fails the suite on it: merge conflicts are handed to a `green` round to resolve, verification rejects leftover conflict markers, and the loop parks only after `loop.max_syncs` syncs (default 2). (#164)
- `loop.merge_method` configuration (`merge` or `squash`) so `land` steps can squash-merge GitHub pull requests.
- Implemented `loop.auto_approve`: when it names a brief template with `EDIT`/`CREATE` lines and one `ACCEPT` line, a loop's proposed task claims are queued automatically up to `loop.max_auto_tasks_per_day`; claim-verify rounds now also record their own claims, appear in `ork loop show` (`claim_rounds` in `--json`), and count toward admission. (#99)
- Automatic single rerun of failed GitHub CI jobs during `land` before parking a loop as `failed-ci`, preventing one-off CI flakes from aborting a run. (#214)
- Outbox notifications when a loop lands or leaves memory entries proposed for review, `runner --check` warnings (when `memory.root` is set) for repositories with active loops lacking a `memory.project.<name>` mapping, and dropping of note sections a role may not write during result validation instead of rejecting the result. (#75)
- Single-command live release scenario suite (`tests/live/run.sh`, `tests/live/scenarios.py`) with extended test doubles to exercise `ork loop` workflows end to end. (#98)
- `ork brief-check` warning when a task's `ACCEPT` command repeats the job's `SUITE`, avoiding redundant full-suite runs during `verify`. (#118)

### Changed

- Raised default `loop.round_timeout_min` from 45 to 120 and `loop.step_timeout_min` from 30 to 60, and added `ork loop resume --set` to change either timeout on running, waiting, paused, or parked loops. (#117)
- Reduced the merge-wait polling backoff cap from 15 minutes to 60 seconds so pending pull requests are checked at least once a minute.
- Released the repository lock while `land` runs its trial suite so ready pull requests no longer wait behind other loops' trial runs, re-read the base right before merging (waiting if it moved), and stopped loop `land` steps from falling back to GitHub auto-merge. (#172)
- Scoped systemd unit names per `ork` instance so multiple instances on the same host do not collide on shared unit names. (#114)
- Appended all loop flags (such as `tdd:off` and `mutation:off`) to the `ork loop show` header line to match `ork loops`, and clarified in `references/loop-roles.md` that every criterion whose proof is `test`, `cmd`, or `output` needs a test, or `redcheck` refuses the `red` round. (#108)
- Added `scripts/version.py pr` check mode for non-release pull requests, switched `.github/workflows/version.yml` to check-only validation, and documented the release pull request workflow in `CONTRIBUTING.md`. (#232)
- Deduplicated shared helper logic across `scripts/orkloop/` (`post`, `flow`, `steps`, `landing`, `tdd`, and `units`). (#76)
- Consolidated command-line construction for loop, claim-verify, and probe rounds into a single `round_argv()` helper.
- Removed comment lines and trailing comments from the repository's Python, shell, and YAML files, enforced by `scripts/check_comments.py` through an opt-in `.githooks/pre-commit` hook (`git config core.hooksPath .githooks`) and a test in `tests/test_ork.py`. (#160)
- Parallelized CI test file execution (running Python 3.10 and 3.14 on pull requests into integration branches, and all five versions on `main` and pull requests into `main`) with superseded-run cancellation and failure log artifact uploads, fixed simulator fake-clock synchronization and other test flakes, added a regression test ensuring the judge sees every open blocker after a verify failure at `loop.max_rounds`, and extended `fake_systemctl` to reach the scope units of a lost step. (#74, #78, #113, #175)

### Fixed

- Loop queue now enforces task `--after` dependencies so dependent loops wait until prerequisite tasks have merged before starting. (#121)
- Per-loop park checks now run before admission control and are no longer skipped for remaining loops after an admission refusal or a full runner tick. (#80, #217)
- Failed admission measurements now count as admission refusals and record one runner-wide `admission-wait` event per failure streak, and `ork loops` flags queued loops as `waiting:admission` after any refusal instead of stalling starts without a trace. (#79)
- Admission refusals on a `land` step no longer reset the merge-wait timeout clock. (#83)
- Transient network errors during `land` now retry with backoff instead of parking the loop after two failures. (#197)
- `ork reconcile` now runs a fresh trial merge against the current base before merging an open pull request. (#86)
- Verification feedback now preserves failing test details instead of tail-truncating `SUITE` output, preventing subsequent `green` rounds from retrying blind. (#182)
- Reviews whose blockers were all dismissed no longer count as blocked rounds against `loop.max_rounds`. (#77)
- Tightened no-sandbox failure detection so ordinary round output mentioning sandbox errors is not misclassified as a sandbox launch failure. (#73)
- Uncollected default `pytest` canary failures now include a hint recommending `loop.canary_template=unittest` for `unittest`-only repositories. (#102)
- Mutation score parsing now merges `stderr` into `stdout` in write order so stdout output no longer masks a score written to `stderr`. (#85)
- With TDD off, verification no longer rejects a `green` round for modifying test files listed under `EDIT` or `CREATE` in its brief, and the `green` prompt states this rule. (#92)
- TDD `redcheck` now accepts an existing baseline-passing test for contract criteria asserting unchanged behavior. (#273)
- Contract criteria about file scope (`git status` or `git diff`) now count as `manual` under TDD and are verified by `ork` rather than blocking `red`, `review`, or `acceptance`. (#279)
- Excluded commit and pull request text from `contract` criteria and updated `review` and `acceptance` rules so those items never cause `acceptance` to answer `cannot tell`. (#202)
- Updated `red` and `green` role instructions to use the Edit and Write tools when Bash sees worktree paths as read-only instead of reporting `blocked`. (#122)
- Narrowed the round Bash deny rules for `ork.py` and the `ork` command so rounds can run `tests/test_ork.py`, and updated `ork brief-check` to warn when an `EDIT` or `CREATE` path matches `loop.protected_globs`. (#190)
- Rounds whose worktree, git directory, or cache resides under `/tmp`, `/var/tmp`, or `/dev/shm` can now read those paths by dropping the read deny rule for that temporary directory. (#96)
- Issue claims whose forge fetch fails no longer remain `proposed` or count against `loop.claim_budget`. (#84)
- Issue claims on repositories whose `origin` is not a forge are now refused immediately instead of staying `proposed`, and failed post outbox rows report error details. (#94)
- Approved public confirmed issue claims now run a fresh duplicate search on the forge before filing. (#95)
- With a non-default `ORK_STATE`, the default memory root (and dossiers), hidden-test store, and agent cache now move to `<STATE>/memory`, `<STATE>-hidden`, and `<STATE>-cache/agent` instead of the default home paths; explicit `memory.root` and `memory.project.<name>` settings still take precedence, while `ORK_HIDDEN` (which must be under `$HOME`) and `ORK_AGENT_CACHE` override the other two and are passed on by the runner's systemd unit. (#93)
- Captured `systemd-run` output in `systemd-run.err` and inspected waiting systemd start jobs so loops parked after stalled starts report why they were lost. (#116)
- Serialized `ork loop runner --check` with `runner-check.lock` so concurrent check invocations fail cleanly instead of racing. (#87)
- `ork loop show` no longer prints `None` model, session, or config-dir fields for step units and displays unit start and end times in local time; `ork status` lists loops and shows parked ones under `Waiting on you` instead of their attempts under `Running`, and a loop's dossier now moves to the archive only once the loop is done. (#97)

### Security

- Closed the `ork loop runner --check` gate by default until a passing check is recorded; while it is closed, only notification post steps run and `ork` sends a one-time notification reporting the closed gate. (#81, #91)
- `ork loop runner --check` no longer relies on agent self-reports for file, socket, and command probes—running them inside each round's sandbox via a standard-library probe program (`scripts/orkloop/check_probe.py`)—and checks the token environment, temp directories, and Bash writes to agent files via a skill-injected witness script, while the agent still runs and reports on the remaining probes (logging untried probes as warnings). (#111, #219)
- Added `Edit` deny rules for `CLAUDE.local.md` and `.mcp.json` in round settings to prevent rounds from modifying local agent or MCP configuration. (#223)
- Masked the state, hidden-test, agent-cache, and session directories behind empty mounts inside round and step `bwrap` sandboxes when those directories are outside `$HOME`. (#233)
- Round launches now refuse to run inside the parent repository checkout instead of an isolated task worktree. (#72)
- Closed gaps in the TDD static anti-tamper scanner (constant string folding, scope-aware alias tracking, `builtins` dictionary mutation, and test-directory listing detection), and ensured `red` rounds no longer leave a temporary directory behind in the hidden-test store. (#82)

## [0.4.2] - 2026-12-05

### Changed

- Changed the license from MIT to the PolyForm Noncommercial License 1.0.0: commercial use is no longer permitted. Releases up to and including v0.4.1 remain available under MIT.

## [0.4.1] - 2026-12-05

### Changed

- Rewrote `README.md` around `ork loop` as the primary workflow, highlighting its phase machine, `bwrap`/FD-3 sandboxing, hidden-test TDD, concrete CLI output examples, and accurate v0.4 setup/landing instructions, with the interactive `/orkestra` skill documented as an optional section.
- Updated `/orkestra-setup` (`orkestra-setup/SKILL.md`) to detect Gitea config and Linux `ork loop` readiness, configure optional `watchdog.wake`, and walk through optional `ork loop` token, budget, `--check`, and systemd unit setup.

### Removed

- Removed `specs/ork-loop/` design and task spec files from the repository.

## [0.4.0] - 2026-12-05

First live release of `ork loop`, a headless, systemd-supervised autonomous task runner
that drives tasks through contract, optional test-first `red`, implementation,
verification, review, judge, acceptance, landing, and memory distillation inside
sandboxed rounds.

### Added

- **Autonomous task loop (`ork loop`)**: SQLite WAL schema for loops, units, commits,
  dossiers, claims, memory entries, hidden tests, baselines, queues, renders, outbox, and
  daily spend; the `proposed` task state; a table-driven phase machine (`start` ->
  `contract` -> `red` -> `green` -> `verify` -> `review` -> `judge` -> `acceptance` ->
  `land` -> `distill` -> `done`); and four-level configuration (`ork config-set`,
  `ork plan-set --loop`, `ork task-set --loop`, `ork loop start|enqueue --set`, and
  `ork loop config`).
- **Detached systemd runner and lifecycle commands**: `ork loop runner` (a `Type=notify`
  systemd user service with watchdog and `OnFailure=ork-notify@`, plus `--units`,
  `--once`, and `--check`), detached round and step scopes (`ork.slice`,
  `orksteps.slice`) that outlive runner restarts, and lifecycle commands `ork loop start`,
  `enqueue`, `pause`, `resume [--phase] [--add-rounds]`, `cancel`, `drain [--off]`,
  `say`, `show [--json]`, and `ork loops [--json]`.
- **Role instructions, schemas, and prompt budgeting**: role prompts and JSON result
  schemas (`references/loop-roles.md`, `references/loop-schemas/`), a stdlib validator
  checking schema and semantic rules (criterion IDs, disputed blockers, dossier note
  sections, TDD-off coverage), and a per-role prompt builder bounded by
  `loop.context_budget`.
- **Test-first TDD, hidden tests, and anti-tamper guards**: optional `red` phase with
  visible and hidden tests, JUnit baseline/redcheck/verify runs, canary tests
  (`loop.canary_template`), leak filtering so hidden-test markers never reach later
  rounds, optional mutation testing (`loop.mutation.*`), and anti-tamper checks for test
  framework imports and frame introspection in non-test code.
- **Admission control, budgets, and waits**: memory/PSI/disk admission checks
  (`admission.*`), automatic slice `MemoryMax`/`MemoryHigh` caps, per-round, per-loop,
  and daily USD/token budgets (`budget.*`), provider-limit and merge-pending backoff
  waits, and outbox notifications via `notify.cmd`.
- **Dossiers, distilled memory, and follow-up claims**: generated per-loop Markdown
  dossiers updated via `ork loop say` and outbox `post` steps; distilled `lessons.md` and
  `reviewer.md` entries managed with `ork memory list|accept|reject`; and agent-proposed
  issues/tasks verified by read-only `claim_verify` rounds, redacted, and managed with
  `ork claim list|approve|refuse`.
- **Loop test suite and simulator**: loop unit/integration test suites
  (`tests/test_loop*.py`) and test doubles (`tests/bin/`).

### Changed

- Moved `ork loop` implementation out of `scripts/ork.py` into the standard-library
  package `scripts/orkloop/`; `scripts/ork.py` retains core orchestration logic and CLI
  wiring, and `CONTRIBUTING.md` reflects the new layout.

### Security

- Agent OAuth tokens (`loop.auth_token_file`, required under `~/.config/`) are passed
  over file descriptor 3 instead of command-line arguments, so tokens never appear in
  process `argv`, systemd unit properties, or the user journal.
- Rounds and step commands run inside `env -i` wrappers and `bwrap` sandboxes (with
  `--unshare-net` on non-setup steps, private tmpfs `$HOME`/`/tmp`/`/run`, and denied
  credential/state/sibling-worktree paths), `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`, git
  config tamper detection, diff secret scanning, and an agent-authority guard
  (`ORK_ROUND`) blocking mutating `ork` calls.
- `ork loop runner --check` probes lingering, `bwrap`, nested user namespaces, token
  isolation, and every role and step sandbox on a scratch repo; any failure (or an agent
  CLI binary change) blocks new units until the check passes.

### Fixed

- Compatibility with Claude CLI 2.1.335 and JSON result schemas that the CLI rejected.
- Local-landing preflight so loops can start and land on repositories without a GitHub
  or Gitea remote.
- `verify` steps without `loop.suite_junit_cmd` configured now run the job's `SUITE` and
  task's `ACCEPT` commands directly instead of skipping verification.
- Blinded rounds now fail when a file tool is blocked by `permission_denials`; Bash
  deny-rule hits are recorded without failing the round.
- User notes added with `ork loop say` now reach subsequent round prompts.
- `ork land` waits for every PR status check on the verified head commit before merging.

## [0.3.0] - 2026-12-01

Gaps found in the first real full-send run (six jobs, 33 PRs, about 24 hours) are now
enforced by `ork` instead of left to prose that faded after context compaction.
Protocol version `orkestra-v4`.

### Added

- `ork dispatch <attempt> [--role review]` prints and records the exact text a worker
  starts with: the rules line, the stored brief's path, REPO, SETUP and a COMMIT line
  that forbids attribution. Retries take `--previous-failure`, review round 2
  `--previous-blockers`.
- `ork brief-check <job> <n>`: required fields, EDIT paths that exist on the newest
  base, CREATE paths that do not, `--uses` decisions that exist, attribution lines,
  test files beside EDIT paths that are out of scope (warning), and ACCEPT failing on
  the base. `ork dispatch` refuses a brief that has not passed it.
- `ork preflight <job>`: fetches origin, warns when the local base is behind and which
  commits since the plan touch the tasks' paths, checks git identity and landing
  access, and runs SETUP and the suite on the newest base. A job's first attempt needs it.
- Programs: `ork program-new`, `ork program-show`, `ork plan-set --program` and
  `--after-jobs`. Program decisions (P<n>) and notes bind every job in it; jobs wait
  for the jobs they come after.
- `ork followups <job> [--promote <draft>]` lists open follow-ups or moves them into
  a draft plan.
- `ork watchdog` reports a stalled run or one past its end time and runs the profile's
  `watchdog.wake` command; `--units` prints a systemd user timer.
- `ork handoff`: the whole state in one block for a compacted or new session, with
  the user's instructions recorded by `ork run-note user`.
- `ork review --dangerously-skip-review --reason` approves without a reviewer, logged
  and shown in `ork status` and the closing card.
- `ork attempt-new --collapse` for a small change the orchestrator makes itself.
- Profile keys `limit.collapse_lines` (40), `limit.fix_lines` (10),
  `watchdog.stale_minutes` (15) and `watchdog.wake`.

### Changed

- `ork review` needs a review dispatch for that round at the attempt's current head;
  `--round` is optional. A commit after an approval needs a new review.
- `ork attempt-set --state` may only move an attempt to kept, failed or discarded;
  approved and the other states come only from the commands that own them.
- `ork land` refuses an attempt no worker was dispatched for, unless it is collapsed.
- `ork verify` caps collapsed attempts and fixes after a review block by changed lines,
  and checks scope against the brief stored in the database.
- `ork close` refuses while follow-ups are open, marks merged tasks as merged, and
  lists skipped reviews.
- `ork attempt-new` refuses after the run's end time and before the job's preflight.
- Briefs are stored under `~/.local/share/orkestra/briefs` (`ORK_BRIEFS`) instead of a
  temporary directory.
- `ork decide` does not record the same decision twice, and `--replace` with the same
  text changes nothing; `ork note` does not repeat an open pitfall or context note.
- A SETUP of `none` means no setup.

## [0.2.0] - 2026-12-01

### Added

- Every pull request bumps the version: the `version` workflow commits the new
  `VERSION` and moves the `Unreleased` entries into its `CHANGELOG.md` section
  (`scripts/version.py`; a `major`, `minor` or `patch` label picks the level, otherwise
  Added/Changed/Removed entries mean minor and the rest patch).
- Every merge to `main` with a new version publishes a GitHub release: tests, release
  notes from the changelog, a source archive and the `v<VERSION>` tag.

### Fixed

- `ork plans` and `ork status` no longer count cancelled tasks in a job's
  `merged/total`, so a job with a dropped task can reach `n/n` (as `ork close`
  already treated it).
- `ork cleanup --help` says that it removes what can go unless `--dry-run` is
  given; it used to read as a listing only.

## [0.1.0] - 2026-12-01

First public release.

### Added

- `/orkestra-setup`, a setup skill that detects the harness and its providers,
  asks which model to use for each role, and saves the answers as a profile in
  the ork database (`ork config-set`, `ork config-show`).
- `ork.py`, a single-file, dependency-free Python CLI storing all orchestration
  state in one SQLite database: plans, numbered decisions with replacement
  history, notes, tasks with dependencies, worker attempts, review rounds, mode
  runs, and an event log.
- Isolated git worktree and branch (`ork/<job>/T<n>.<attempt>`) per attempt,
  recorded in SQLite before creation.
- `ork verify` enforcing a clean worktree, file scope against the brief's
  `EDIT`/`CREATE` paths, an untouched parent checkout, acceptance checks, and
  the test suite.
- Review gate capped at two rounds and enforced in code by `ork review`.
- `ork land` running a trial merge on the newest base with `SETUP` and the test
  suite, then landing through a GitHub PR merged only at the verified commit
  (`--match-head-commit`) or a local merge when GitHub is not used.
- Gitea pull request landing (`--landing gitea`, auto-detected via
  `/api/v1/version`) using Python's standard library, a `0600` credentials file
  (`~/.config/orkestra/gitea.env`, `ORK_GITEA_ENV`), a host-scoped local git
  credential helper (`ork git-credential`), CI status and review merge gates
  (`GITEA_IGNORE_CHECKS`, `GITEA_REVIEWERS`), and `ork pr [--wait]` status
  inspection.
- Safe cleanup (`ork clean`, `ork cleanup`), crash recovery (`ork reconcile`),
  final proof and closing (`ork close`), and confirmation-gated job discard
  (`ork discard`).
- Orchestrator skill files: `SKILL.md`, `protocol.md` (`orkestra-v3`),
  `worker-rules.md`, `modes.md` (`cowork`, `plan`, `full send`, `night`, and
  short commands), and `harnesses.md`.
- `install.sh`, helper scripts (`snap.sh`, `overlap.sh`), and a test suite
  (`tests/test_ork.py`) using scratch repositories and a fake `gh`.

[Unreleased]: https://github.com/erentaskiran/orkestra/compare/v0.9.0...HEAD
[0.9.0]: https://github.com/erentaskiran/orkestra/compare/v0.8.1...v0.9.0
[0.8.1]: https://github.com/erentaskiran/orkestra/compare/v0.8.0...v0.8.1
[0.8.0]: https://github.com/erentaskiran/orkestra/compare/v0.7.5...v0.8.0
[0.7.5]: https://github.com/erentaskiran/orkestra/compare/v0.7.4...v0.7.5
[0.7.4]: https://github.com/erentaskiran/orkestra/compare/v0.7.3...v0.7.4
[0.7.3]: https://github.com/erentaskiran/orkestra/compare/v0.7.2...v0.7.3
[0.7.2]: https://github.com/erentaskiran/orkestra/compare/v0.7.1...v0.7.2
[0.7.1]: https://github.com/erentaskiran/orkestra/compare/v0.7.0...v0.7.1
[0.7.0]: https://github.com/erentaskiran/orkestra/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/erentaskiran/orkestra/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/erentaskiran/orkestra/compare/v0.4.2...v0.5.0
[0.4.2]: https://github.com/erentaskiran/orkestra/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/erentaskiran/orkestra/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/erentaskiran/orkestra/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/erentaskiran/orkestra/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/erentaskiran/orkestra/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/erentaskiran/orkestra/releases/tag/v0.1.0
