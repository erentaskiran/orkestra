# Changelog

All notable changes to this project are documented here. This file follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/). The release workflow publishes the
section for the tagged version as the GitHub release notes.

## [Unreleased]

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

[Unreleased]: https://github.com/erentaskiran/orkestra/compare/v0.5.0...HEAD
[0.5.0]: https://github.com/erentaskiran/orkestra/compare/v0.4.2...v0.5.0
[0.4.2]: https://github.com/erentaskiran/orkestra/compare/v0.4.1...v0.4.2
[0.4.1]: https://github.com/erentaskiran/orkestra/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/erentaskiran/orkestra/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/erentaskiran/orkestra/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/erentaskiran/orkestra/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/erentaskiran/orkestra/releases/tag/v0.1.0
