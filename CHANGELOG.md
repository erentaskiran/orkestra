# Changelog

All notable changes to this project are documented here. This file follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/). The release workflow publishes the
section for the tagged version as the GitHub release notes.

## [Unreleased]

## [0.5.0] - 2026-12-05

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
[0.5.0]: https://github.com/erentaskiran/orkestra/compare/v0.4.1...v0.5.0
[0.4.1]: https://github.com/erentaskiran/orkestra/compare/v0.4.0...v0.4.1
[0.4.0]: https://github.com/erentaskiran/orkestra/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/erentaskiran/orkestra/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/erentaskiran/orkestra/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/erentaskiran/orkestra/releases/tag/v0.1.0
