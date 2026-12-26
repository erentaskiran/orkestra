# The `ork` CLI

`ork --help` lists the commands. `ork <command> --help` shows the flags of one.

`ork issue <n>` takes one issue, `ork issue show <n>` prints what became of it, and `ork issue take <n>` moves its claim to this machine. `ork issue watch <job> on|off` lets ork take new issues by itself, and `ork issue watch` shows what is on, see [Steering a loop](operations.md#steering-a-loop). `ork issue --new` opens the issue from a text, see [New work from a text](#new-work-from-a-text).

| Area | Commands |
|---|---|
| Issues to loops, a trial for small bugs | `issue` |
| Loops | `loops`, `loop start`, `loop enqueue`, `loop show`, `loop config`, `loop pause`, `loop resume`, `loop answer`, `loop cancel`, `loop end-command`, `loop drain`, `loop say` |
| Runner | `loop runner`, `loop step`, `loop event` |
| For programs | `snapshot`, `result`, `diff`, `setup`, `watch`, `replay` |
| Your own suites | `heavy` |
| What no test holds | `loose` |
| Agent token | `token` |
| Claims and memory | `claim list`, `claim approve`, `claim refuse`, `memory list`, `memory accept`, `memory reject` |
| Plans | `plan-new`, `plan-set`, `plan-move`, `plans`, `plan-show`, `decide`, `note`, `note-close`, `program-new`, `program-show`, `followups` |
| Tasks | `task-add`, `task-set`, `ready`, `uses`, `preflight`, `brief-check` |
| Specs and promises | `spec new`, `spec add`, `spec drop`, `spec accept`, `spec keep`, `spec approve`, `spec show`, `spec gaps`, `spec recheck` |
| Attempts and gates | `attempt-new`, `attempt-set`, `attempt-show`, `dispatch`, `verify`, `review` |
| Landing and cleanup | `gh-login`, `land`, `pr`, `reconcile`, `clean`, `close`, `discard`, `cleanup`, `git-credential` |
| Runs, profile, state | `run-start`, `run-note`, `run-show`, `run-end`, `config-set`, `config-show`, `status`, `log`, `handoff`, `watchdog` |
| Runner service | `service`, `install` |

## New work from a text

`ork issue --new [--job=<job>]` reads a text from stdin, opens an issue with it in the repository of the job, and then does what `ork issue <n> --job=<job>` does with that issue. Without `--job` it takes the job of the current folder. It prints the number as `#<n>`, the address of the issue and the loop as `L<id>`.

```sh
ork issue --new --job=rate-limit < idea.txt
```

- The first line is the title, the rest the body. One line alone is both. Title and body go out as they are; only empty lines at the start and end of the body are dropped.
- ork adds nothing to the text. When the title or the body holds anything that `ork snapshot` hides, such as a token, nothing is opened.
- The same text for the same repository within 10 minutes after the issue was opened opens no second issue: ork goes on with the first one and says that it was opened already. When ork is killed, or GitHub's answer is lost, right after the opening, a second call can open a second issue.
- It works where `ork issue <n>` works, which is GitHub only.

`ork issue --new --dry-run` opens nothing and prints one line of JSON: `{"repo": "<owner/name>", "public": true|false|null, "title": "...", "body": "..."}`. `public` is null when GitHub does not tell the visibility. `--dry-run` goes only with `--new`.

| Code | Meaning for `issue --new` |
|---|---|
| `0` | The issue is open and its loop is queued, or the dry run printed its line. |
| `1` | GitHub did not answer, or did not take the issue. |
| `2` | Wrong arguments, an empty text, an empty first line, or a title of more than 200 characters with nothing below it. |
| `3` | Refused: the text holds a secret, or `ork issue <n>` refuses the job or the issue. |

When the issue is open and the loop cannot be made, ork names `#<n>` and the command `ork issue <n> --job=<job>` that goes on with it, and ends with the code of that command.

## For programs

`ork snapshot [L<id>] [--days N]` prints what a program shows of the loops, or one loop in detail. It reads `ork.db` and writes nothing to it.

- Success is exit `0` and exactly one line of JSON on stdout.
- Any other exit has nothing on stdout and one sentence on stderr: `2` for an unknown loop or a `--days` outside 1 to 3650, `1` for an `ork.db` that cannot be read.
- A damaged `ork.db` is exit `1` here, not `65`.
- `format` in the answer is `1`. It goes up when a key goes away or changes its meaning, not when a key is added.
- An older ork has no such command and answers exit `2` with "invalid choice".
- `paused`, one key at the top of both answers, is `null`, or `{since, now}` while `ork loop pause --all` holds: `since` is the time in epoch seconds of the first such command, `now` is true when it was given with `--now`.
- `step` of a loop with a running unit has `can_end`: true when `ork loop pause L<id> --now` would end the unit, false when the unit would finish first.
- `short` of each loop is a short title beside the full `title`: what will be different when the work is done, in at most 60 letters. It is `null` when no round gave a good one, as for an older loop.
- `recent` holds the loops that ended today, or in the last `N` days with `--days N`. A call with many days costs more, so it is not for every 2 seconds.
- `held`, one key at the top of both answers, says why no loop starts. It is `{since, why}` while the last tick of the runner refused a start, for example for too little free memory or disk: `since` is the time in epoch seconds of the first refused tick in a row, `why` is the limit with the measured value. It is `null` when no refusal stands. `since` is `null` when it cannot be read, and `why` may then be empty or unclear.
- `min_mem_gb` and `min_disk_gb` in `limits` are the minimums of free memory and free disk, in GB, that a start needs: `admission.min_mem_gb` and `admission.min_disk_gb`. Without a setting, also with `unset`, they are the defaults `6` and `20`. They are `null` when the stored value is no number.

### Failing tests, why a loop ended and findings

Every loop, in both answers, has `failing`, `failing_more`, `ended_why` and `findings`.

- `failing` holds the ids of the tests that failed in the last run by ork (verify, or the trial on the newest base) of the newest commit that ork made in the loop, at most 50; `failing_more` is how many are left out. Tests that already failed on the base are not in it. `failing` is `[]` when that run was green. It is `null`, and `failing_more` with it, when ork has not run tests on that commit, refused the work before a test ran, or cannot name everything that failed. Ids come from a JUnit report or from the output of unittest and pytest.
- `ended_why` is one sentence of at most 200 characters about what stopped a parked or cancelled loop, with the number of the limit and, when known, how many tests still fail. It is `null` for all other loops.
- `findings` holds the blocking findings of the reviews of the loop, the newest first, at most 20. A finding that ork dismissed because its proof did not check is not in it. It is `[]` when no review was accepted, and `null` when one was but nothing of what it said is recorded.

A row of `findings` is `{round, at, text, file, line, repaired}`: `round` is the `seq` of the review round as in `units`, `at` its end in epoch seconds and `text` the sentence of the reviewer. `file` and `line` are the place at the reviewed commit; both are `null` when the reviewer gave none, or the file is not in the change or has no such line. `repaired` is the time, in epoch seconds, by which a later review no longer held the finding: the end of the last work round before that review, else the end of that review. It is `null` while the newest review holds the finding or no later review has ended.

### Questions and their answers

The `stop` of a parked loop has `questions`, a list of texts, and `choices`, a list of the same length and order with the answers that the round sees for each question. `questions` is empty when the stop has no question or the result of the round cannot be read, and `choices` is then empty too.

An entry of `choices` is `null` for a question without answers: an open one, one whose answers break the limits below, or one of an older loop. Otherwise it is `{answers, advised, why}`:

- `answers`: 1 to 4 of `{text, cost}`. `text` is the answer in one sentence; `cost` says what that way costs or loses, or is `null`.
- `advised`: the number, counted from 0, of the answer that the round would take, or `null`.
- `why`: why it would take that one, or `null`.

`text`, `cost` and `why` have at most 200 letters on one line. The answer to a question is still a text, with `ork loop say` or `ork loop answer`.

### Limits of a loop and what a stop wants

Every loop that has not ended has `limits`, rows `{limit, unit, used, allowed}`. `allowed` is `null` when the limit is off. The whole `limits` is `null` when the stored config of the loop cannot be read.

| `limit` | `unit` | `used` counts |
|---|---|---|
| `loop.max_total_rounds` | `rounds` | all counted rounds |
| `loop.max_rounds` | `rounds` | blocked rounds |
| `loop.max_syncs` | `syncs` | sync steps that ended ok |
| `budget.loop_usd` | `usd` | money spent; `allowed` is `null` for `none` or `unset` |
| `challenges` | `rounds` | accepted challenge rounds, only for a loop of `ork issue` |

The `stop` of a parked loop has `about`, `wants` and `command` beside `reason`, `detail` and `questions`.

`about` is:

- `limit`: ork has checked that a limit stops the loop.
- `other`: something else stops it, such as a red check, a conflict or a question about no file.
- `unknown`: ork cannot tell.

`wants` is a list of rows `{limit, unit, wants, claimed, answer}`, empty when there is nothing to name. `wants` in a row is the new value of the limit, or for `files` (unit `file`) the path of one file from the top of the repository. It is `null` when no amount is known. `claimed` is true when only the agent says so. `answer` is:

- `allow`: a person can allow it.
- `never`: no answer may, such as for a protected or fixed file, or for `budget.round_usd`.
- `already`: the loop may do it now.
- `unknown`: not checked, or no amount is known.

A row of `files` also has `change` and `change_command`. `change` is the exact change that the round wants in the file, `{line, before, after}`: `line` is the number, from 1, of the first line it replaces, or before which it adds; `before` are the lines that stand there now, empty when lines are only added; `after` are the new lines, empty when lines are only taken away. The lines have no line end. `change` is `null` when the round named none, when a verify and not a round named the file, when `before` is not what stands at that line in the work of the loop, when the line lies past the end of the file, when a side has more than 20 lines or an entry holds a line break, when the file cannot be read as UTF-8 text, and when something in it would be hidden as a secret.

`change_command` is one shell line `ork loop resume L<id> ... --since <n> --allow-change <path>` that allows exactly this change for this loop only. It is `null` when `change` is `null` or `answer` is `never` or `unknown`. It does not raise a limit of money.

The rows of `loop.max_total_rounds`, `loop.max_rounds` and `budget.loop_usd` in a `limit` stop are those that are used up. The other rows are:

| stop | row |
|---|---|
| `max-rounds` | `files` for each file that the last verify refused, or that a blocked green round names |
| `question` | `files` for each file that the round names |
| `max-challenges` | `challenges` |
| `timeout-twice` | `loop.round_timeout_min` or `loop.step_timeout_min` (`minutes`), answer `unknown` |
| `budget-hit-twice` | `budget.round_usd` (`usd`), answer `never` |
| `failed-twice` after a kill at the unit's own memory limit | `loop.unit_memory_max` (`bytes`), answer `unknown` |

A `failed-twice` after any other kill for memory is `unknown`, and without one it is `other`.

`command` is one shell line `ork loop resume L<id> ...` that allows every row with answer `allow` for this loop only. It is `null` when no row is `allow`, when a row is `never` or `unknown`, or when ork cannot print a command that works.

`ork loop resume L<id> --allow-change <path>` lets a parked loop make the change that its present stop shows for this path, and nothing else in the file. It can be repeated and goes with the same options as `--allow-file`, with the same refused files. A later `ork verify` and the verify step accept the file when its difference to the base is made of the allowed changes, each at the place where it was shown; several changes of one file add up. It exits `3`, with nothing changed, when the stop has no `change` for one of the paths, when the loop is not parked, or when `--since` is given and the loop has moved.

### What a loop changed and what proves it

`ork result L<id>` says what one loop changed and what proves it. `ork diff L<id>` prints its diff, for all files or with `--file <path>` for one file, given as a path from the top of the repository. Both read `ork.db`, the files of the loop and the objects of its repository. They write nothing, take no lock, call no network and run no program that a git configuration names. They work for a running loop, for one that ended without a merge and for a merged one. A merged loop is answered from [the record of the merge](configuration.md), and without a usable record from git while git has the commit. Work that is not committed yet is in neither answer.

- Success is exit `0` and exactly one line of JSON on stdout.
- Any other exit has nothing on stdout: `2` with one line on stderr for an unknown loop, a `--file` that is not in the diff or a `--file` outside the repository, `1` for an `ork.db` that cannot be read, `3` when an agent round calls them.
- `format` is `1` in both answers. It goes up when a key goes away or changes its meaning, not when a key is added.
- `null` for a fact means that it was not recorded, and its key then stands in `not_recorded`. Nothing is guessed. An empty list says that there were none.
- Every string goes through the same hiding of secrets as `ork snapshot`.

The keys of `ork result`:

| key | what it holds |
|---|---|
| `format`, `id` | the version of the format and the number of the loop |
| `title`, `issue`, `pr`, `state`, `started`, `ended`, `usd` | as in `ork snapshot L<id>` |
| `base`, `head` | the commit the work stands on and the newest commit of the work |
| `files` | `{path, added, deleted}` for each changed file; both counts are `null` for a binary file |
| `failed_before` | `{kind, name}` for what ork saw failing before the change and passing at `head`. `kind` is `test` (a visible test of the red round, by its id), `hidden` (one row for each hidden test, `name` is `null`), `accept` (the ACCEPT that the briefcheck saw failing, `name` is the command) or `proof` (the command of a promise proof). It is `null` while no verify step has passed `head` |
| `tests` | `{unit, passed, failed, skipped}` of the newest complete test run of ork whose counts it can read, from a verify or trial step; `unit` is the number of the step and an error counts as failed. It is `null` when a newer red SUITE does not say how many tests failed |
| `checks` | the checks of the pull request as stored at the merge, `null` before a merge or when they could not be read |
| `claimed` | what agents say, apart from what ork checked. `claimed.reviews` has `{unit, findings, passed_later}` for each review that blocked, oldest first: `findings` are `{id, text}` of its blocking findings without those that ork dismissed, and `passed_later` says whether a later review passed |
| `not_recorded` | the keys among `base`, `head`, `files`, `failed_before`, `tests` and `checks` that are `null` |

The keys of `ork diff`:

| key | what it holds |
|---|---|
| `format`, `id` | as above |
| `base`, `head` | as above |
| `file` | the path of `--file`, else `null` |
| `diff` | the git patch, at most 1 MiB (1048576 bytes of UTF-8). A longer one ends at a line end, and a line that does not fit is left out whole. Bytes that are not UTF-8 become the replacement character |
| `missing` | the number of bytes left out, `0` when nothing is. It is `null` when `diff` is `null`, and for the last file of a stored diff that was cut at the merge, as ork cannot tell whether that file is whole. It never stands in `not_recorded` |
| `not_recorded` | the keys among `base`, `head` and `diff` that are `null` |

### Setup

`ork setup` prints what this machine still lacks before the first loop. It repairs, downloads and starts nothing that is missing; it only names the command for a person.

- Success is exit `0` and exactly one line of JSON on stdout.
- An `ork.db` that cannot be read is exit `1`, with nothing on stdout and one sentence on stderr.
- It writes nothing. Without an `ork.db` the answer is complete: the settings have their defaults, `queued` is `0` and `repos` is `[]`, and neither `ork.db` nor its folder is made.
- `format` in the answer is `1`, with the same rule as for `snapshot`. `version` is the version of this ork and `path` the real path of its `ork.py`.

| part | what it means |
|---|---|
| `needs` | Rows `{id, ok, text, fix}`, always in this order: `git` (2.31 or newer), `bwrap` (on `PATH`), `userns` (a real start of a `bwrap` inside a `bwrap`, as a round needs it), `socat` (on `loop.step_path`), `timeout` (`loop.timeout_bin`), `systemd` (`systemctl --user` answers), `claude` (on `loop.step_path`), `identity` (git has `user.name` and `user.email`), `curl` (on `PATH`, or `claude` is already on `loop.step_path`, as only its installation needs curl), `memory` (the free memory reaches `admission.min_mem_gb`, or that limit is `0`), `disk` (the free disk of ork's state folder reaches `admission.min_disk_gb`, or that limit is `0`). `memory` and `disk` are a measurement of this moment, made as admission makes it, and do not keep a setup from being complete; their `fix` is always `null`. `text` says what was found or what is wrong. `fix` is `null` when `ok`, else shell commands to paste as a whole (a command can take more than one line), or `null` when there is none. A missing package has the same line for `git`, `bwrap`, `socat`, `curl` and `gh`, so show it once. |
| `token` | `{set, since, refused, text}`: whether `loop.auth_token_file` gives a token, the time of that file in epoch seconds, and why a named file gives none. `refused` is true when the last ended round was refused this token; a new token file ends it at once. |
| `github` | `{gh, login, text, fix}`: whether `gh` is there and `gh auth status` succeeds. `text` is what `gh` said when it is not logged in. `gh` is optional, so it is not in `needs`. |
| `runner` | `{on, check, failed, other, check_rounds, check_round_usd}`: whether a runner is on; whether the recorded check passed and is for the agent CLI of now; the failed probes of that check, or one text that says why it did not finish; the `ork.py` that the installed runner unit starts when it is not of this checkout; how many rounds `ork loop runner --check` starts and the USD limit of each. |
| `budget` | `{round_usd, loop_usd, daily_usd}`, `null` for no limit. |
| `queued` | The loops that a runner would work on: not done, cancelled, parked or paused. |
| `repos` | Rows `{job, repo, landing, suite, setup, ready}` for the jobs in draft, next or open that have a repository, the oldest first. `ready` is true when the job is not a draft and its newest preflight passed. |
| `live` | `{ok, why, text}`: whether `ork watch` and `ork replay` have a reader that works. `why` is `null` when `ok`, else `missing` (there is no `ork-read`), `machine` (it cannot be started on this machine) or `version` (it does not fit this ork or its rules, also when it gives no answer to them). `text` is the path of the reader, or a sentence that says what is wrong. It is not in `needs`: without a reader a setup is still complete. |

A call takes well under a second plus the question of `gh` to GitHub, but up to 2 minutes when programs hang, so a window must not wait for it.

### Live events

`ork watch [L<id> ...] [--from <place>[,...]] [--past <place>[,...]]` prints what the agents of the loops do, one JSON object per line. [Live agent events](events.md) describes the lines.

- It follows all loops that run: `running` or one of the `waiting:` states. Loops, rounds and session files that come later are followed too, within 2 seconds. With `L<id>` it follows only those loops.
- A loop that it follows is told to its end, also when it ends, parks or is paused, and goes on when it runs again. A loop that had ended before the watch saw it comes only when `--from` names it.
- It goes on until its stdout is closed or it gets SIGTERM or SIGINT.

`ork replay L<id> [--past <place>[,...]]` prints the events of all rounds and steps of one loop, running or ended, in the order of their numbers, and ends.

- `--from` goes on behind each place, which is the `at` of an event. Of a loop that is named there, units with a smaller number than the newest one named do not come, unless they are named too; units with a greater number come whole. `L1/u2:0:-` is the start of that unit.
- `--past` leaves out the one line that begins at each place and prints a `gap` with `skipped` in its stead. So a line on which the reader dies does not hide the rest: give the last `at` that came. Give all places of earlier runs again.
- Both commands only read. The secrets that ork knows go to the reader, which hides them. With `--past` a copy of the session is made in a folder that only this user can read, and removed at the end.
- A place in another form, or of a loop that does not exist, is exit `2` with nothing on stdout.
- When ork ends by itself the last line is `{"k":"end","why":...}`. `done` and `updated` are exit `0`; `missing`, `machine` and `version` are exit `1`. When `ork-read` dies, its last line of stderr goes to stderr, and the exit is `1` without an `end`.
- The reader is `cli/bin/ork-read` with `cli/bin/ork-read.rules.json`, else `blood/out/ork-read` with `blood/rules.json`. The archive of a release and the packages of the window bring the first; in a checkout `blood/build.sh` makes the second, which needs Clang 16 or newer. A link does not count.

### Actions

A program acts with these commands. Their exit codes are those of the table [Exit codes](#exit-codes).

| a person wants | command | what is special |
|---|---|---|
| to answer a question | `ork loop answer L<id> --since <n>` | The text is on stdin. It becomes the user's note and the loop resumes, both or nothing. `<n>` is `since` of the loop in `ork snapshot`. Exit `3` when the loop has moved since, or when the resume would override a block. `--add-rounds <n>` is as for resume. |
| to try again | `ork loop resume L<id> --since <n>` | Exit `3` when the loop has moved since, or when the resume would override a block. |
| to leave a note | `ork loop say L<id> --by user -- <text>` | Keep this order. The loop stays as it is. |
| to pause a loop | `ork loop pause L<id>` | The running unit finishes first. |
| to stop a loop now and go on later | `ork loop pause L<id> --now` | Ends the running unit, unless it pushes, merges or changes the loop's git state; the resume runs it again. One line per loop says `ended` and the unit, or `finishes`. |
| to pause every loop | `ork loop pause --all` | Also with `--now`. No queued loop starts and no parked loop goes on by itself. |
| to end that | `ork loop resume --all` | Resumes only the loops that `pause --all` has paused. A drain stays on. |
| to cancel a loop | `ork loop cancel L<id>` | The attempt is kept and the worktree stays. |
| to cancel a loop only as you last saw it | `ork loop cancel L<id> [--queued] [--since <n>]` | With `--queued`, `ork loop cancel` cancels only a loop that has not started: no step or round of it ever began. `<n>` is `since` of the loop in `ork snapshot`; with `--since <n>` it cancels only a loop that has not moved since. With both, both must hold. A refusal ends with exit `3` and changes nothing. |
| to end a command that hangs in a round | `ork loop end-command L<id> [--started <time>] [--yes]` | Ends only the command that the agent waits for, and the round goes on. Without `--yes`, `ork loop end-command` changes nothing and prints the command line, secrets hidden, with `started <time>`. With `--started <time>`, as printed, it ends nothing when another command runs by then. Exit `3` when no round or no command runs, or when ork cannot tell which processes belong to the command; `1` when a process still runs after the signals. |
| to start no queued loop | `ork loop drain` | Running loops go on. |
| to start queued loops again | `ork loop drain --off` | Lifts the drain. |
| to turn an issue into a loop | `ork issue <n> --job=<job>` | Without `--job` it takes the job of the current folder, and a program has none. |
| to approve a proposed claim | `ork claim approve <n>` | A task claim needs `--brief` and `--accept`. |
| to refuse a proposed claim | `ork claim refuse <n>` | |
| to accept a lesson | `ork memory accept <id>` | |
| to reject a lesson | `ork memory reject <id>` | |

- The program shows stdout and stderr as they are.
- It does not end a command that takes long: `issue` and `claim approve` talk to GitHub and can be half done.
- Approving a task claim needs `--brief` and `--accept`.

### The token

`ork token` takes the agent token of `claude setup-token` on stdin, tries it with one short answer of Claude and only then stores it:

```sh
ork token < token.txt
some-program-that-prints-it | ork token
```

In a terminal, `ork token` alone asks for the token without showing it; paste it on one line. It takes no argument, because the shell's history keeps what is typed on the command line.

The token goes into the file that `loop.auth_token_file` names, when a round can use that file, and else into `~/.config/orkestra/claude.token`, which the setting then names.

| Code | Meaning for `token` |
|---|---|
| `0` | The token is kept. |
| `1` | It was not tried or not written, for example without network or `claude`. When the output says that the token is in the file, run the command again. |
| `2` | An argument was given. Make a new token, because the shell's history has this one. |
| `3` | Refused: Claude refuses the token, or the input is no agent token (nothing, an API key, too long or not visible ASCII). |

The token is not stored anywhere else: not in `ork.db`, not in an event and not in another file, and no output shows it.

### Spans

Every loop has `spans`, the time from `created` to `ended` in pieces `{kind, round, start, end, usd, failed, why}`. Each piece starts where the one before ends. The last one has `end` null while the loop has not ended. A loop that ended in the minute of its creation without a unit has `[]`.

A stage has a `round`: how often the loop has come to this stage from another one. A wait in between, a retry and a second step do not count.

| Stage | The loop |
|---|---|
| `plan` | made its brief and contract |
| `build` | wrote tests or code |
| `check` | verified the work |
| `review` | had the work reviewed, judged or accepted |
| `merge` | landed the work |

`failed` is true for a stage that sent the work back, ended in a park with a red result (for example `max-rounds` or `failed-ci`), or ended in a unit that was neither `ok` nor stopped by a provider limit.

A wait has `round` null. `why` is null where nothing more is known.

| Wait | The loop waited |
|---|---|
| `queue` | before its first unit |
| `person` | parked; `why` is the park reason |
| `paused` | paused |
| `ci` | for checks, CI or a rerun; `why` says which |
| `place` | for a suite's place (a trial also for another loop's merge) or the memory limit; `why` says which |
| `provider` | for the provider |
| `other` | for a cause that no event tells; after another merge that is still pending, `why` says what it waits for |

A look at CI, and a round that met the provider limit again, is part of the wait and no stage; its `usd` counts there. The `usd` of claim rounds is in no span. Event times have whole minutes, so an `other` of less than 60 s is part of the span before it.

The spans cannot tell:

- That the runner was off or the machine slept. Every wait can hold such hours and keeps its cause.
- That a started loop waits because `loop.parallel` is full. It is `other`; `place` means only a suite's place or the memory limit.
- Why a loop stood in the queue.
- That a park which ork ended by itself was not waiting for a person. It is `person` all the same.
- On Gitea, that a wait is for a person's review. It is `other`, and `why` names the reviewer.

## GitHub login

`ork gh-login` logs `gh` in to github.com without a terminal. It runs `gh auth login` for the web flow, with git over https and the `workflow` scope. As soon as `gh` has named the one-time code and the address, it prints one line of JSON on stdout:

```json
{"code":"ABCD-1234","url":"https://github.com/login/device"}
```

Open the address and enter the code there. The command waits for this, then runs `gh auth setup-git --hostname github.com`, so that git uses the login.

- Exit `0` means that both worked. Exit `1` says on stderr what went wrong. When the login worked and `setup-git` did not, it says that `gh` is logged in and which command is left.
- `setup-git` replaces a credential helper for github.com and gist.github.com in `~/.gitconfig` and leaves the others.
- Remotes that use ssh do not change.

## Exit codes

| Code | Meaning |
|---|---|
| `0` | The command succeeded. |
| `1` | A check failed. The output says why. |
| `2` | Wrong arguments, or no such job, task, note, attempt or loop. |
| `3` | Refused by a rule, for example a live loop, the review limit, an unsafe delete, unmerged tasks or a setting at a wrong level. Never work around it. |
| `65` | `ork.db` is damaged. |

### Exit code 65

Any command that finds the damage prints the steps to restore a daily copy, and ends with `65`. The runner is not started again. A command that does not touch the damaged part still works.

- Everything after the copy is lost.
- After the restore, the runner drains the queue and pauses the loops of the copy. Run `ork loop resume <L-id>` for each loop that is to go on, then `ork loop drain --off`.
- Copies made by 0.6.0 or by hand lack the mark for this. Run `ork loop drain` and pause their loops yourself before you start the runner.

The [protocol](../skills/orkestra/references/protocol.md#9-loops) has the steps in full.
