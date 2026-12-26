# Operations

## Watching a loop

```console
$ ork loops
L1 rate-limit T1  review/running  rounds 4 (blocked 0)  sonnet/opus  12 min  $1.84  94210 tokens  last unit-start 2026-12-22 16:48  [mutation:off tdd:off]
unmanaged claude processes: 0
```

`ork loops` lists every loop: phase and state, the short reason of a park, rounds, models, time, spending and the last event. Its last line counts `claude` processes that ork did not start, such as your own sessions. `ork loop show <L-id>` goes deeper: why it is parked or waits for its merge, its rounds and steps with their sessions, folders, results and spending, its claims, the path of its log (the dossier) and its frozen settings. Both take `--json`.

## Steering a loop

**Leave a note.** `ork loop say <L-id> "<note>"` adds a note to the log, and the next rounds read it. It counts as the orchestrator's note; `--by user` marks it as yours.

**Pause.** `ork loop pause <L-id>` lets the running round or step finish and starts nothing new until you resume.

- `--now` ends the running unit at once, with all its processes, when you need the machine. After the resume the same round or step runs again, and the ended one counts toward no limit of rounds; what it cost counts as money spent. What it changed and did not hand over stays in the worktree. A step that pushes, merges or changes the loop's git state (`start`, `setup`, `commit`, `collect`, `sync`, `land`) finishes first. When the line says that a unit could not be stopped, give the command again.
- `ork loop pause --all`, also with `--now`, does this for every running or waiting loop. Until `ork loop resume --all` no queued loop starts and no parked loop goes on by itself.

**Resume.** `ork loop resume <L-id>` continues a paused or parked loop. `ork loop resume --all` ends `pause --all`: it resumes only the loops that `pause --all` has paused, and a drain stays on.

- `--phase <phase>` goes back to an earlier phase that the loop had reached. `--phase sync` makes a merge that is still in progress in the worktree anew and drops conflicts that you resolved there by hand; a plain `ork loop resume` keeps them, unless the loop parked in `sync` itself. Before ork drops the merge, it keeps a copy of the files that git tracks there, as they are on the disk; `ork log` shows the event `sync-kept` with the git command to see the copy. After a review that blocked, when no review has seen the change, or while a review is still due, `--phase acceptance` is refused. `--phase land` merges all the same, as your decision: ork prints what it overrides and records it. A loop of `ork issue` cannot go back to `start`, `brief` or `challenge` once `contract` has run, because the worktree may then hold the fix. `--phase challenge` is also refused while findings are open and from `brief`: a `brief` round comes first. After the park `max-challenges` a plain resume leads to that `brief` round, and `--phase contract` goes on with the brief as it is: `contract`, `green`, `review` and `acceptance` then get the findings as open findings. From any other park in `brief` or `challenge`, `--phase contract` is refused. To overrule a finding, say so with `ork loop say` before you resume.
- `--add-rounds <n>` raises a round limit that a parked loop has reached. Without it, resuming gives one more round.
- `--allow-file <path>` lets a paused or parked loop change one file that its brief does not list, also a test file, and can be repeated, in one call or in later ones. Only this option does that: no answer or note widens what a loop may change. The path names one exact file from the root of the repository; a folder, a pattern and a path outside the repository are refused, and so are a file that matches `loop.protected_globs`, `.git`, `.claude`, `CLAUDE.local.md`, `.mcp.json` and the fixed test of the brief. One refused path refuses the whole call. The permission counts for this loop only and cannot be taken back. It also counts for a file that is not there yet: when a later round writes a test with this name, the coding round may change it, but not when the brief round makes it the fixed test. The rounds that follow are told about it, the review still reads what changed in the file, and `ork log` shows the event `files-allowed`.
- `--allow-change <path>` lets a parked loop make only the change of this file that the stop shows (`change` in `ork snapshot`), and can be repeated. The rest of the file stays closed: verify refuses any other line, line end or file mode. The permission counts for this loop only and cannot be taken back. A file that `--allow-file` refuses is refused here too. The rounds that follow are told about the change, and `ork log` shows the event `change-allowed`.
- `--set <key>=<value>` changes `loop.round_timeout_min`, `loop.step_timeout_min`, `loop.unit_memory_max`, `budget.loop_usd`, `loop.ci.expect` or `loop.ci.missing_min`. This also works while the loop runs or waits. `budget.loop_usd` can only be raised: the value must be above the present limit of the loop and above what it has spent. With it, a loop that parked as `loop-usd` goes on.
- `--take-job-suite` gives the loop the job's current `SUITE` and `SETUP`. This also works while it is queued, runs or waits. When the task has a brief, the last passing `ork brief-check` must have seen them.

**Cancel.** `ork loop cancel <L-id>` stops what is running, keeps the attempt and its worktree, and marks the loop `cancelled`. ork does not close its pull request, and cancel names it: if it is still open, close it before the task runs again, or both can be merged.

**End a hanging command.** A command that never ends, for example one that waits for input, costs the round its time. `ork loop end-command <L-id>` shows the command that the agent of the running round waits for, and since when. Add `--yes` to end it with all processes below it, and `--started <time>` to end it only when it is still the one you saw. The agent sees that its command was killed and goes on. The round keeps its limits, and the dossier notes what was ended.

**Take over an issue.** A loop of `ork issue` has the claim of its issue: the ref `refs/ork/issues/<n>` at `origin`, which belongs to one ork at a time. ork frees it once the loop is `done` or `cancelled`. While another ork has the claim, a loop neither pushes its head nor starts a merge; it parks and names the claim. When the loop parks like this after ork put its pull request into a merge queue, ork takes it out again. A paused loop keeps its entry in the queue. When that ork is gone for good, or the work is to go on here, `ork issue take <n>` moves the claim to this machine and names the open pull requests that close the issue. Then run `ork loop resume <L-id>`, or `ork issue <n>` when no loop here works on it. An ork knows its claims by the file `claim-id` in its state folder: delete that file in a state folder that you copied to another machine, or both count as the same ork.

**Take new issues by itself.** `ork issue watch <job> on` lets ork look about every 10 minutes for open issues of its own login in the repository of the job, and start `ork issue` on them, the oldest first. `ork issue watch <job> off` ends that and stops no loop. `ork issue watch` shows each watching job, the last look, and the issues that ork did not take with the reasons. It is off by default, needs `budget.daily_usd`, and only one job can watch a repository.

- ork takes issues that were opened after `on` and do not have the label `ork-found`, and any issue with the label `ork`, also an older one. An issue that an agent opens with your login is taken too.
- ork takes the next issue only while fewer than two runs of `ork issue` in the repository are unfinished, also counting those that you started, and paused and parked ones. A loop parked as `question` or `not-for-a-loop` does not count until it is resumed. When runs that only you can move on have held both places for an hour and an issue waits for a place, one notification names them: parked runs, paused runs, and with `loop.merge_by=person` runs whose ready pull request waits for you, with its number. It comes again only after a place got free and both filled up once more.
- An issue that `ork issue` refuses is asked again when it changes or after a day. One that another ork has claimed is not taken here by itself while it is open.
- ork does not look during `ork loop drain`. Watching ends when the job is no longer in `next` or `open`, and when a copy of `ork.db` is put back.

What bounds the cost:

1. After `budget.daily_usd` is reached no new loop starts, also none that a look had queued already, and no look asks GitHub. Running loops go on. So a day costs at most the daily budget plus what two runs in each watched repository still spend, each at most `budget.loop_usd` and one round more. With `budget.loop_usd` at `none` or `unset` only the limit of rounds bounds a run. A night has two dates, so two daily budgets.
2. Nothing but the daily budget bounds a flood of unclear issues, because a run that waits for your answer gives its place to the next one.
3. An answer resumes its loop although the budget of the day is spent: 20 answers at once can cost 20 times `budget.loop_usd`.

**Drain.** `ork loop drain` starts no queued loop while the active ones go on to `done` or `parked`. `ork loop drain --off` ends that.

**Follow-ups.** `ork claim list`, `ork claim approve` and `ork claim refuse` handle the issues and tasks that agents propose. `ork memory list`, `ork memory accept` and `ork memory reject` handle the proposed entries of `lessons.md` and `reviewer.md`; `reject` also takes back an accepted one.

## What a loop waits for

A wait ends by itself, with two exceptions: `waiting:brief-check`, and a wait for a new token or login. `ork loops` shows a wait as the state, or in brackets at the end of the line.

| Shown | It waits for |
|---|---|
| `waiting:admission` | memory, disk, memory pressure, or its turn |
| `waiting:provider` | the end of a provider limit or outage |
| `waiting:merge` | the checks, the merge, GitHub, or your checkout |
| `waiting:deps` | the tasks named with `--after` to merge |
| `waiting:brief-check` | you |
| `heavy-wait <n> min` | a place to run its suite |
| `budget-stop` | the next day: a daily limit is reached |

- **`waiting:admission`** is followed in brackets by the limit and the measured value.
- **`waiting:provider`** tries again by itself, less and less often. When the message of the limit names a reset time, no loop starts a round before it. The loop parks after `loop.provider_wait_max_h`. When the provider refuses the agent token, or `loop.auth_token_file` is empty, missing or not readable, the loop waits until the file is right, without a time limit. These waits and an outage count apart: each has its own notification, and only an outage can park the loop.
- **`waiting:merge`** also covers GitHub being down, an ended login of `gh` or git, and, with a [local merge](landing.md#local-local), a checkout of yours that is not ready. The loop parks after `loop.merge_wait_max_h`, except while a ready pull request waits for a person ([`loop.merge_by=person`](landing.md#a-person-merges-loopmerge_byperson)). The time in which the server cannot be reached does not count: the loop goes on waiting, and you get one notification that names the network. An ended login, a rate limit, HTTP 500, a transfer that broke off and a push that was ended at its time limit do count.
- **`waiting:brief-check`** means that the brief or `ACCEPT` of a queued loop changed after its last passing check. Run `ork brief-check <job> <n>`.
- **`heavy-wait`** is the wait for a place under `loop.max_heavy`, or for the merge of another loop that would make this loop's trial useless.

## Your own suites

A suite that you or an agent session starts while loops run can join their queue:

```bash
ork heavy -- python3 -m pytest -q
```

It waits for a place under `loop.max_heavy`, runs the command in the slice of the loops with the memory limit `loop.unit_memory_max`, and ends with the command's exit code. Commands go in the order they came and before the loops; after each one a waiting loop goes next. When the command ends or the terminal closes, what it left running is ended too.

- Exit `75`: no place after `--wait-max` minutes (default 60). The command did not run.
- Exit `124`: the command ran longer than `--run-max` minutes (default 120) and was ended.

A process that needs more memory than the limit is killed, often without a message (exit `137`). `ork config-set loop.unit_memory_max <size>` raises the limit, for the loops too.

An agent session whose tools have a time limit starts it in the background, because the wait counts too.

## Which changed lines no test holds

After a merge, ork can find the changed lines that no test of the loop notices. It splits the merged change into pieces, one for each hunk of `git diff`, undoes one piece at a time and runs the tests again. You then have to read only the pieces that nothing noticed.

```bash
ork config-set loop.loose_check on     # the runner tries each merged loop by itself
ork loose L<id>                        # print the result
ork loose L<id> --run                  # try the loop now
```

| Setting | Default | Meaning |
|---|---|---|
| `loop.loose_check` | `off` | `on` or `off`: the runner tries merged loops |
| `loop.loose_max_pieces` | `50` | the most pieces tried per loop |
| `loop.loose_max_min` | `60` | the most minutes of test runs per loop |

All three are profile settings that are read when they are needed, so a change also applies to loops that exist.

**When it runs.** The runner starts a trial after everything else, when admission allows it and a place of `loop.max_heavy` is free. The trial runs at the lowest priority. It stops at once when a loop or an `ork heavy` waits for a place or for memory, and goes on later; pieces that have a result are not run again. The setting reaches every merged loop whose trial is not done, also loops that were merged before you turned it on, newest first. A trial that ends three times without any new result is not started again, and neither is one whose merged commits git no longer has. `ork loose L<id> --run` still reaches each of them.

**`--run`** tries the loop now, also with the setting off and without a runner, and replaces an older result. It waits for a place in the queue of `ork heavy`; without one after 60 minutes it ends with exit `75`. A loop that is not merged is refused with exit `3`.

**Which tests run.** The task's `ACCEPT` and, for a loop with a red round, the visible tests that this round wrote, taken from the report of `loop.suite_junit_cmd`. Each run is in a fresh worktree after `SETUP`, in the step sandbox without network, with the limits of `verify`. The full change is run first. The trial costs no tokens and pushes nothing.

**Which lines are pieces.** Files that match `loop.test_globs` are left out, and so are documents, which are the files ending in `.md`, `.markdown`, `.rst` or `.adoc`, and no others. Hunks with only blank lines or comment lines are left out too; ork knows the comments of common languages by the ending of the file and takes any other line for code. Renames without changed lines, mode changes and binary files have no pieces.

**The output** is one JSON object:

```json
{"loop": 7, "done": true, "pieces": [{"file": "src/calc.py", "lines": [8, 10], "result": "loose", "tests": [], "why": ""}]}
```

- `pieces` is `null` for a loop that was not tried. Once a trial has begun, it lists every piece in the order of `git diff`, also while the trial is stopped.
- `done` is `true` once every piece has its result.
- `lines` is the first and last line in the merged file that the piece changed or added; where lines were only removed, it is the line after which they stood. Line `0` means the top of the file, or a file that was deleted.
- `tests` names what failed without a `held` piece: the `ACCEPT` command or test ids.
- `why` says why a piece is `unclear` or `left-out`.
- `result` is `null` for a piece that was not tried yet, else one of:

| `result` | Meaning |
|---|---|
| `held` | a test that passes with the full change failed without the piece |
| `loose` | no test failed without the piece |
| `unclear` | ork could not tell: a time limit, the undo does not apply, or the tests fail also with the piece in place |
| `left-out` | over `loop.loose_max_pieces` or `loop.loose_max_min` |

`held` means that a test noticed the piece, not that the piece is right. `loose` means that none of these tests noticed it; another test of the project may.

## What needs you

A loop parks, with a `park_reason`, when it meets

- an open question;
- an issue that is no work for a loop (`not-for-a-loop`);
- a finding that blocks in the third or a later `challenge` of a brief (`max-challenges`); the message marks it with `(blocks)`;
- a gap in the request (`request-gap`);
- a spending limit or a round limit;
- an error that repeats;
- a broken rule;
- an expected check that never appeared (`ci-missing`);
- with `loop.merge_by=person`, a pull request that was closed (`pr-closed`) or merged so that it does not count (`merge-not-counted`);
- a landing that failed.

The notification says why it parked, and so do `ork loop show <L-id>` and a line in the output of the runner. The dossier has the questions and findings. Answer with `ork loop say`, and go on with `ork loop resume <L-id>`.

**A question about the fixed test.** When a loop of `ork issue` parks with a question after its `brief` round and the question is about the fixed test, that test cannot change in this loop. Run `ork loop cancel <L-id>`, write what was learned as a comment on the issue, and run `ork issue <n> --job <job>` again. The new loop reads the comment when the account of `gh` wrote it; comments of others are left out.

**An answer on the issue.** When ork wrote the questions of a `brief` round on the issue of a loop of `ork issue`, the author of the issue can answer there, in one comment below ork's question. While the loop waits, ork looks about every 10 minutes, adds the author's comments to the stored text of the issue and resumes the loop. This works for the first question of a loop; answer a later one with `ork loop say`. The look ends, with one notification (`answer-ended`), when the issue is closed, its title or text changed, ork's question is gone, or somebody else edited the text or a comment of the author. The loop then stays parked: answer with `ork loop say` and resume it. When ork could not read the issue for a day, one notification (`answer-unread`) says so, and ork tries again every hour. During `ork loop drain` ork does not look. When ork may have sent the question and could not confirm it for a day, one notification (`comment-failed`) says that the comment may be on the issue. ork then reads no answer there: answer with `ork loop say` and resume the loop.

**Some parked loops resume by themselves**, at most five times. The reasons are: work that got lost, a provider limit that lasted too long, a network failure or ended login in a `start` or `sync` step, a time in which systemd started nothing, and an `ork.db` that was locked for a moment (`loop-error`). When the job lands through GitHub or Gitea, a network failure in `start` or `sync` counts apart from the others. The loop then resumes only after the git server has answered ork, however long that takes, and stays parked when the step fails after five such resumes in a row. A job that lands locally has five resumes for all reasons together. `ork loop cancel` or `ork loop drain` stops all of this. [Limits](limits.md#going-on-without-you) names the cases where a loop stays parked although the cause is gone.

These also need you:

- a new agent token, or a new login of `gh` or git;
- the approval of claims, promises and memory entries;
- a task for a promise that is `broken`;
- a damaged `ork.db`, see [exit code 65](cli.md#exit-code-65).

No notification reaches you until you set `notify.cmd`. With it you hear of parks, broken promises, and waits longer than `notify.wait_hours` (default `2`).

While `notify.cmd` fails, a notification waits and is sent when the command works again; ork tries every 30 minutes, more often at first and once a day after about three days. What waited arrives in one message. Meanwhile the last line of `ork loops` says that notifications do not work, why, how many wait and since when. The command has 60 seconds; then ork ends it, which counts as a failure. A message that alone keeps failing while later ones arrive is given up: an `outbox-failed` notification has the start of its text.
