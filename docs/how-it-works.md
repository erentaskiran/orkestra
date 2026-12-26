# How it works

## Why the loop is outside the agent

Agents that run alone break down for reasons that a better prompt does not fix:

- **Old context.** A long session that is resumed again and again collects old diffs and summaries, until the model forgets decisions and repeats mistakes.
- **Fitted tests and wandering edits.** An agent that sees all tests and may write everywhere edits unrelated files, weakens assertions, or fits the code to known inputs.
- **No limits.** It runs with your credentials, your other repositories and no spending limit, and may merge a branch that is red or not reviewed.

So `ork` keeps the loop outside the model. It is a Python program with one SQLite database (`ork.db`), and a `systemd --user` service can run it.

- Every round starts with only its role text, the numbered criteria, the loop's log and the worktree. Nothing of an earlier conversation comes along.
- Scope, protected files, spending limits and merge conditions are checked in code. A violation fails (exit `1`) or is refused (exit `3`).
- Every try at a task has its own git worktree and branch, `ork/<job>/T<n>.<attempt>`.

```console
$ ork verify rate-limit/T2.1
VERIFY FAILED
- files outside EDIT/CREATE: src/billing/invoice.py
# exit 1

$ ork loop start rate-limit 1
REFUSED: rate-limit T1 already has a live loop L1
# exit 3
```

## The phases

```mermaid
flowchart TD
    Start["start"] --> Contract["contract"]
    Start -- "from ork issue" --> Brief["brief"] --> Briefcheck["briefcheck"] -- "pass" --> Challenge["challenge"] -- "none blocks" --> Wrong["wrong"] -- "no finding, or after the first challenge none that blocks" --> Contract
    Briefcheck -- "refused once" --> Brief
    Challenge -- "a finding blocks" --> Brief
    Wrong -- "the first challenge has any finding, or ACCEPT passes without a patch" --> Brief
    Wrong -- "refused once" --> Challenge
    Contract -- "TDD on" --> Red["red (visible + hidden tests)"]
    Red --> Green
    Contract -- "TDD off" --> Green

    subgraph Cycle["Implement and verify"]
        direction LR
        Green["green"] --> Verify["verify"]
        Verify -- "pass" --> Review["review"]
        Review -- "pass (acceptance on)" --> Accept["acceptance"]
        Verify -- "fail" --> Green
        Verify -. "same findings, no change" .-> Verify
        Review -- "blocked" --> Green
        Accept -- "not met" --> Green
    end

    Green -. "dispute" .-> Judge["judge"]
    Cycle -. "blocked = max_rounds" .-> Judge
    Judge -. "all overruled" .-> Verify
    Judge -. "upheld (below max)" .-> Green
    Judge -. "upheld (at max)" .-> Parked["parked (max-rounds)"]

    Review -- "pass (acceptance off)" --> Land["land"]
    Accept -- "met" --> Land
    Land -. "checks stay red" .-> Green
    Land --> Distill["distill"] --> Done["done"]
```

**`start`** (step). Makes the worktree. With `loop.suite_junit_cmd` set, it also runs the job's setup command, where a failure fails the step, and records which tests pass before the change.

**`brief`** (round, only in a loop of `ork issue`). Turns the issue into a brief with an acceptance test. ork commits only the new test files that the round names, removes everything else that it left in the worktree, and stores the brief and its `ACCEPT` in the task. A question parks the loop as `question`. An issue that is no work for a loop, for example because it is solved already, parks it as `not-for-a-loop` with the reason.

**`briefcheck`** (step in the phase `brief`). Checks the brief before any work starts. It refuses a test that `verify` would refuse later, when `green` can no longer repair it, and runs each command of `ACCEPT` twice on the base: both times a test must fail. A test that passes, is skipped, does not load or runs into the time limit is no such failure. A refusal goes back to the `brief` round with all reasons and the output of the refused run. A second refusal parks the loop as `invalid-twice`, and the message names the reasons.

**`challenge`** (read-only round, only in a loop of `ork issue`). A fresh round tries to break the brief and its test before any code is written. It sees the issue, your notes, the brief and what `ACCEPT` printed on the base, but no earlier finding and no reason of the author. Without a finding it gives at least three wrong solutions as patches, for the step `wrong`. Each finding says whether it blocks and what goes wrong when it is ignored. It blocks when the result would still be wrong although the later rounds know the finding, when no right solution can pass the test, when the test depends on chance, or when the brief or the test tells the fix or lets existing tests be weakened. A case that `ACCEPT` misses, a test that refuses one of several right ways and a point that the brief leaves open do not block.

All findings of the first challenge go back to the `brief` round, and `briefcheck` then refuses the same brief with the same test. From the second challenge on, only one with a finding that blocks goes back, with all its findings, and from the third on it parks the loop as `max-challenges`. After `ork loop resume` the `brief` round repairs the brief and one more challenge looks at it; `ork loop resume <L-id> --phase contract` goes on with the brief as it is.

Findings of which none blocks go on with the loop as open findings, and so do those that you go past with `--phase contract`. `contract` writes a criterion for each, `green` gets the case right and adds a test for it, and `review` and `acceptance` check it. `verify` then accepts a new test file beside the fixed test that the brief does not list. A new `brief` round ends the open findings. The log has a `challenge-carried` event with them, and the dossier has every finding in full, under Follow-ups.

**`wrong`** (step in the phase `challenge`). Proves that the test catches wrong solutions. ork applies each patch of the `challenge` alone to the commit that `briefcheck` saw and runs `ACCEPT` there, at most the first six. One that passes is a finding of the challenge, with its patch, and is tried again after each later challenge until the third. It does not block: after the first challenge the loop goes on to `contract` with it. A test that passes without any patch depends on chance, and that finding blocks. The challenge is refused and runs again when fewer than three patches count, or when none of them changes what `ACCEPT` prints or its exit code. A patch does not count when git does not apply it, or when it changes nothing, has more than 10,000 characters, or touches a test or a protected file. A second refusal parks the loop as `invalid-twice`, and the message names the reasons. When the challenge has a finding that blocks, nothing runs. When it has only others, ork tries the known wrong solutions of earlier challenges, asks for no new ones and refuses nothing.

**`contract`** (read-only round). Turns your request and the brief into numbered criteria that can be checked (`K1`, `K2`, …), and lists the packages the change needs.

**`red`** (round, only with TDD). Writes failing tests before any code exists, some visible and some hidden, and property tests where they fit. It also adds the packages from the contract.

**`setup`** (step, without TDD, when the job has a setup command). Runs the command in the loop's worktree, the one in which `green`, `review` and `acceptance` work, so that these rounds find what it makes, such as `.venv`. It runs before the first of these rounds, and again before the next of them after a commit, such as one that changed a dependency file, or after a `brief` round. With uncommitted work or a merge in progress in the worktree it does not run, and the round finds what was there before. A failure there does not stop the loop. What the command writes beside ignored files is not kept: ork resets tracked files and removes new ones that git does not ignore. The checks do not use this environment, they run the setup command in their own fresh worktrees.

**`green`** (round). Writes the change. It never sees hidden tests and cannot edit protected files. With TDD it cannot edit test files either. Without TDD it writes the tests itself: in the test files that the brief names, or in any when the task has no brief. The test that the `brief` round committed is fixed: `verify` refuses a head where it was changed, renamed or deleted. The `review` is then told to look for tests that were weakened.

**`verify`** (step). Checks, in the worktree and in fresh copies:

- a clean tree, and only files that the brief names under `EDIT` and `CREATE`;
- protected files, signs of tampering, and secrets in the diff;
- the job's quick check, such as a linter, when `loop.quick_check` is set. It runs before the tests, so its findings go back to `green` at once;
- the visible and hidden tests, and the mutation score when it is set up;
- the proof of each [promise](specs.md), alone in a fresh worktree.

When `green` changed nothing and `verify` finds the same again, ork repeats `verify` instead of `green`, unless the next `green` would run on a stronger model, or somebody wrote a note or changed a setting or the task in between, or a judge ruled. A repeated `verify` counts as a blocked round.

When the base was merged into the branch since the loop began, what only that merge brought is not held against the loop. A suppression, a skip, a tripwire or a use that `verify` calls tampering does not count in a line that the same file of the merged base has. A protected file or test file that is as git merges the two sides without a conflict is no change of `green`. A file that was renamed counts as the same file.

With `loop.trial_suite=ci` the job's suite is left to the checks of the pull request.

**`review`** (read-only round). Checks the diff against the criteria and looks for tests that were gamed. It must also judge a suite failure that went away on the next run, and failed GitHub checks that passed after the rerun.

**`judge`** (read-only round). Decides when `green` disputes a finding, or when the number of blocked rounds reaches `loop.max_rounds` while a finding of a review is still open. When only `verify` blocked, the loop parks without a judge.

**`acceptance`** (read-only round, on by default). Checks from the outside whether your request is met. A criterion that it cannot judge gets one more round, with the brief. When every criterion is met but the request is not, the loop parks as `request-gap`.

**`trial`** (step in the phase `land`). Merges the change onto the newest base in a throwaway worktree, and runs the setup command, the suite and the promise proofs there. It runs again when the base moves before the merge. With `loop.trial_suite=moved` or `ci`, the trial before the push leaves the setup command and the suite to the checks of the pull request.

**`land`** (step). Runs no suite. It lands what the trial passed as a GitHub or Gitea pull request or as a local merge, and waits for the pull request's checks and those named in `loop.ci.expect`. Failed GitHub checks are run again once. When they then pass, a `review` reads their log before the merge. When they stay red, a `green` round gets an excerpt of the log.

**`distill`** (read-only round). Writes down what later tasks should know, for `lessons.md` and `reviewer.md`. The work is merged by then: when a spending or round limit is reached, the round fails twice or the worktree is gone, the loop is `done` without lessons, and `ork loop show` says why.

Two more ways through:

- When the trial merge conflicts or its suite is red, a `sync` step merges the new base into the branch. The loop then goes back to `verify`, or to `green` for conflicts.
- A question from `brief`, `contract` or `green`, a "cannot tell" from `acceptance`, a reached limit or a broken rule [parks the loop](operations.md#what-needs-you).

## The sandbox

- Every round, and every command from your repository (setup, suite, hidden tests, mutation, proofs), runs in a `bwrap` sandbox with a clean environment. Its home directory, `/tmp` and `/run` are private and empty. It cannot read your credentials, other worktrees or `ork.db`.
- Commands from your repository have no network, except the setup command. Rounds do have network.
- The part of a step that needs `ork.db`, git and the forge runs outside `bwrap`, also with a clean environment.
- Rounds and commands run in the systemd slice `ork.slice`, the steps around them in `orksteps.slice`. What is running survives a restart of the runner.
- A round gets the agent token through a file descriptor. It never stands in a command line, a systemd property or the journal.
- `ork` refuses every command that changes state when a round calls it. ork also notices when a round changes `.git/config`, and stops a diff that holds the agent token or a known format of a GitHub, Anthropic or AWS key or a private key. Other secrets it does not recognise. While a merge of the base is in progress, a key format does not count in a line that the same file has in the merged base or on the branch. The agent token is still searched in the whole diff. A refusal then leaves the merge in progress.

## Test-first mode

With TDD on, the tests are written by another round than the code. It is on when `loop.suite_junit_cmd` is set, so that ork can read test results, or when you force it with `loop.tdd=on`:

```bash
ork plan-set rate-limit --loop 'loop.suite_junit_cmd=pytest -q --junitxml={junit}'
```

If your suite runs only `unittest`, also set `loop.canary_template=unittest`.

- At least `loop.hidden_ratio` of the tests are hidden from `green`.
- What a round prints is filtered before it reaches the loop's log or a later prompt. A round that leaks a marker of a hidden test does not count.
- Production code that imports a test framework or inspects its caller (`sys._getframe`, `inspect`, `sys.settrace`) fails `verify`.
- `loop.mutation.cmd` can measure how strong the tests are.

## Limits on money and memory

- **Money.** There is a limit per round, per loop and, if you want, per day in dollars or tokens. A round that was cancelled before it reported its cost counts with the full limit of a round toward the day.
- **Memory of a unit.** `loop.unit_memory_max` limits each round, step and step command. A limit on the slice holds all of them together.
- **Room to start.** New work waits when free memory or disk is too low, or memory pressure too high. ork measures the disk that holds its state; a small `/tmp` can be below the limit.

[Configuration](configuration.md) has the names and defaults.

## Log, memory and follow-ups

- **Dossier.** Every loop keeps a Markdown log. You can steer a running loop with a note: `ork loop say`.
- **Memory.** Finished loops propose entries for `lessons.md` and `reviewer.md`. Those that you accept with `ork memory` go into the prompts of later rounds.
- **Issues found on the way.** When a round finds a problem outside its task, a read-only round checks the claim first. For a private repository the issue can be posted after the loop. For a public one it waits for `ork claim approve`. Later rounds of the loop see what it has proposed already, as far as there is room in the prompt, and are told not to propose it again.
- **Tasks found on the way** wait as `proposed` for `ork claim approve`.
