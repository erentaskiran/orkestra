# The `ork` CLI

`ork --help` lists the commands. `ork <command> --help` shows the flags of one.

`ork issue <n>` takes one issue, `ork issue show <n>` prints what became of it, and `ork issue take <n>` moves its claim to this machine. `ork issue watch <job> on|off` lets ork take new issues by itself, and `ork issue watch` shows what is on, see [Steering a loop](operations.md#steering-a-loop).

| Area | Commands |
|---|---|
| Issues to loops, a trial for small bugs | `issue` |
| Loops | `loops`, `loop start`, `loop enqueue`, `loop show`, `loop config`, `loop pause`, `loop resume`, `loop cancel`, `loop drain`, `loop say` |
| Runner | `loop runner`, `loop step`, `loop event` |
| For programs | `snapshot` |
| Your own suites | `heavy` |
| Claims and memory | `claim list`, `claim approve`, `claim refuse`, `memory list`, `memory accept`, `memory reject` |
| Plans | `plan-new`, `plan-set`, `plan-move`, `plans`, `plan-show`, `decide`, `note`, `note-close`, `program-new`, `program-show`, `followups` |
| Tasks | `task-add`, `task-set`, `ready`, `uses`, `preflight`, `brief-check` |
| Specs and promises | `spec new`, `spec add`, `spec drop`, `spec accept`, `spec keep`, `spec approve`, `spec show`, `spec gaps`, `spec recheck` |
| Attempts and gates | `attempt-new`, `attempt-set`, `attempt-show`, `dispatch`, `verify`, `review` |
| Landing and cleanup | `land`, `pr`, `reconcile`, `clean`, `close`, `discard`, `cleanup`, `git-credential` |
| Runs, profile, state | `run-start`, `run-note`, `run-show`, `run-end`, `config-set`, `config-show`, `status`, `log`, `handoff`, `watchdog` |

## For programs

`ork snapshot [L<id>] [--days N]` prints what a program shows of the loops, or one loop in detail. It reads `ork.db` and writes nothing to it.

- Success is exit `0` and exactly one line of JSON on stdout.
- Any other exit has nothing on stdout and one sentence on stderr: `2` for an unknown loop or a `--days` outside 1 to 3650, `1` for an `ork.db` that cannot be read.
- A damaged `ork.db` is exit `1` here, not `65`.
- `format` in the answer is `1`. It goes up when a key goes away or changes its meaning, not when a key is added.
- An older ork has no such command and answers exit `2` with "invalid choice".
- `recent` holds the loops that ended today, or in the last `N` days with `--days N`. A call with many days costs more, so it is not for every 2 seconds.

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
