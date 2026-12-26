# Configuration

## Levels

A setting can come from four levels. A later one wins:

| Level | Set with |
|---|---|
| **P**rofile | `ork config-set <key> <value>` |
| **J**ob | `ork plan-set <job> --loop <key>=<value>` |
| **T**ask | `ork task-set <job> <n> --loop <key>=<value>` |
| **S**tart | `ork loop start <job> <n> --set <key>=<value>`, or `ork loop enqueue` |

`ork loop config <job> <n>` shows every setting of a task, its value and its level.

- When a loop starts, its settings are frozen. So are the job's `SUITE` and `SETUP`; `ork loop resume <L-id> --take-job-suite` takes the new ones. `ork loop resume <L-id> --set budget.loop_usd=<n>` raises the money limit of one loop.
- A task with a brief enters a loop only with the values that its last passing `ork brief-check` saw. So set what decides which checks run on the task or the job before that check, and not with `--set`.

## Common settings

### Agent and models

| Key | Default | Levels |
|---|---|---|
| `loop.auth_token_file` | unset, required | P |
| `loop.implementer.model` | `sonnet` | P J T S |
| `loop.reviewer.model` | `opus` | P J T S |
| `loop.escalate_after` | `2` | P J T S |

- `loop.auth_token_file` is the [token file](setup.md#the-token).
- When no level sets the implementer model, `green` uses the model of the task (`ork task-add --model`).
- `acceptance`, `judge` and `distill` have keys of their own, such as `loop.acceptance.model`, and default to `opus`.
- The effort of every role defaults to `high`.
- After `loop.escalate_after` blocked rounds, `green` moves up to the model in `loop.escalate_model` (`opus`).

### Tests

| Key | Default | Levels |
|---|---|---|
| `loop.tdd` | `auto` | P J T S |
| `loop.suite_junit_cmd` | unset | P J |
| `loop.hidden_ratio` | `0.3` | P J T S |
| `loop.quick_check` | unset | P J |
| `loop.canary_template` | `pytest` | P J |
| `loop.test_globs` | common test paths | P J |
| `loop.protected_globs` | common config files | P J |

- `loop.tdd`, `loop.suite_junit_cmd` and `loop.hidden_ratio` belong to the [test-first mode](how-it-works.md#test-first-mode).
- `loop.quick_check` is a fast command such as a linter. `green` is told to run it, and `verify` runs it before the tests, without network and for at most 10 minutes. `{base}` in it becomes the base commit. Exit `0` passes, and exit `1` with output sends the loop back to `green` with that output. Any other end, also exit `1` without output, means that the command itself is broken: after a second try the loop parks. The command can only look, because the worktree is read-only for it: name `ruff check`, not `ruff check --fix`. Its tool must be inside the step sandbox, for example as a real file in a directory of `loop.step_path`.
- `loop.canary_template` is the test that proves that your test runner notices a failure: `pytest` or `unittest`.
- `green` may not edit files under `loop.test_globs` when TDD is on, and never those under `loop.protected_globs`: build and test configuration, manifests, lockfiles, CI, and instruction files for agents.

### Rounds and waits

| Key | Default | Levels |
|---|---|---|
| `loop.max_rounds` | `3` | P J T S |
| `loop.max_total_rounds` | `12` | P J T S |
| `loop.provider_wait_max_h` | `6` | P J T |
| `loop.merge_wait_max_h` | `24` | P J T |
| `loop.ci.expect` | unset | P J T S |
| `loop.ci.missing_min` | `60` | P J T S |

- `loop.max_rounds` counts blocked rounds before `judge` or a park. `loop.max_total_rounds` counts all rounds.
- The two wait limits are hours before a loop parks. Time while the runner is off does not count.
- `loop.ci.expect` names checks that must appear on the pull request, joined with `;`. A loop that misses one for `loop.ci.missing_min` minutes parks as `ci-missing`.

### Who merges

| Key | Default | Levels |
|---|---|---|
| `loop.merge_by` | `ork` | P J T |

`ork` merges the pull request of a loop itself. `person` makes the loop stop at the open, ready pull request and leave the merge to a person; [Landing](landing.md#a-person-merges-loopmerge_byperson) says what it does then. A later level wins, and a loop keeps the value it was created with.

### Where the suite runs before a merge

`loop.trial_suite` (default `always`, levels P J) counts only for loops that merge to GitHub:

| Value | Effect |
|---|---|
| `always` | The suite runs in every trial merge on this machine. |
| `moved` | The suite is left to the checks in `loop.ci.expect` before the push. |
| `ci` | Like `moved`, and `verify` leaves the suite out too. Not when `loop.suite_junit_cmd` is set or the task has no `ACCEPT`. |

`moved` and `ci` have two conditions:

- The named checks run the whole suite on the merge commit of a `pull_request` event. ork cannot see whether they do.
- The base branch is never force-pushed. With any other base branch keep `always`, and read [what happens to a rewritten base](limits.md#merging).

With `moved` and `ci` the suite still runs on this machine before the merge when a named check was skipped, the base moved, the pull request changes `.github/`, or its branch also has a pull request into another base.

### Money and machine

| Key | Default | Levels |
|---|---|---|
| `budget.round_usd` | `5` | P J T S |
| `budget.loop_usd` | `20` | P J T S |
| `budget.daily_usd` | unset | P |
| `loop.unit_memory_max` | `25%` | P J T S |
| `loop.max_heavy` | `1` | P |
| `loop.loose_check` | `off` | P |
| `loop.loose_max_pieces` | `50` | P |
| `loop.loose_max_min` | `60` | P |
| `admission.min_mem_gb` | `6` | P |
| `admission.min_disk_gb` | `20` | P |
| `admission.max_psi` | `10` | P |
| `admission.slice_max` | `60%` | P |
| `admission.cpu_weight` | `20` | P |
| `admission.cpus` | unset | P |

- `loop.unit_memory_max` is a share of the machine, a size (`8G`, `900M`) or `none`.
- `loop.max_heavy` is how many steps may run a suite at once, over all loops. Steps that only run promise proofs do not count. The step that checks the proofs of a review and the commands of the contract takes no place either, and neither does the SETUP it runs first. `none` also ends the wait for the next loop to merge: every loop with an open pull request then runs its trial at once.
- `loop.loose_check` lets the runner try, after a merge, which changed pieces no test holds, within `loop.loose_max_pieces` pieces and `loop.loose_max_min` minutes per loop; see [Operations](operations.md#which-changed-lines-no-test-holds).
- `admission.max_psi` is the Linux memory pressure above which nothing new starts.
- `admission.cpu_weight` is the `CPUWeight` of `ork.slice`, from `1` to `10000`. `admission.cpus` caps its CPU in cores; `none` removes the cap.

### Memory and alerts

`memory.root` and `notify.cmd` are unset by default (level P): another place for dossiers and memory, and the command that ork calls to alert you.

## Paths and environment variables

| What | Default | Override |
|---|---|---|
| State database | `~/.local/state/orkestra/ork.db` | `ORK_STATE` (directory) |
| Daily copies of it | `~/.local/state/orkestra/backup/ork-<date>.db` | `ORK_STATE` |
| Worktrees | `~/.local/share/orkestra/worktrees/<repo>/<job>/T<n>.<attempt>` | `ORK_WORKTREES` |
| Stored briefs | `~/.local/share/orkestra/briefs/<job>/T<n>.md` | `ORK_BRIEFS` |
| Loop sessions | `~/.local/share/orkestra-sessions` | `ORK_SESSIONS` |
| Round caches | `~/.cache/orkestra/agent` | `ORK_AGENT_CACHE` |
| Dossiers and memory | `~/.local/share/orkestra/memory/<repo>/ork` | `memory.root`, `memory.project.<repo>` |
| Hidden tests | `~/.local/share/orkestra-hidden/L<id>` | `ORK_HIDDEN` |
| GitHub CLI | `gh` | `ORK_GH` |
| Gitea credentials | `~/.config/orkestra/gitea.env` | `ORK_GITEA_ENV` |
| Seconds between polls of `ork pr --wait` | `30` | `ORK_POLL_SECONDS` |

- When a loop has merged its pull request, `loops/L<id>/merged.json` and `loops/L<id>/merged.diff` in the state folder keep what it changed, also after the branch, the worktree and the commit are gone. Both files are readable for the owner only.
  - `merged.json` holds `base` and `head` (the commit the loop's work stands on, and the merged, verified commit), `files` (`path`, `added` and `deleted` lines for each changed file; both counts are null for a binary file), `checks` (`name`, `result`, `started`, `ended` and `link` for each check of the pull request) and `diff_missing`. A time or link that the forge does not give is null. On Gitea, `started` and `ended` are the times at which the commit status was created and last updated. `checks` is null when they could not be read.
  - `merged.diff` is the diff from `base` to `head`. It is stored up to 5 MiB, and `diff_missing` is the number of bytes that are not stored. A binary file is only named.
  - When the record cannot be stored, the loop goes on and you get one `record-failed` notification.
  - Loops merged before this change have no record, and a job that lands with a local merge gets none.
- The runner makes the daily copies and keeps the newest 14.
- The runner removes the folder of an ended post step (`loops/L0/u<seq>` in the state folder) by itself, 10 days after the step ended. Look into a failed post step before then.
- With `ORK_STATE` set, three defaults move with it: briefs to `$ORK_STATE/briefs`, round caches to `$ORK_STATE-cache/agent`, hidden tests to `$ORK_STATE-hidden/L<id>`.
- `ORK_AGENT_CACHE` may not lie inside the state, sessions or hidden-test directory.
- `ORK_HIDDEN` must be under `$HOME` and may not overlap the state, sessions or cache directory.
