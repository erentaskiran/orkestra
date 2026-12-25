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
