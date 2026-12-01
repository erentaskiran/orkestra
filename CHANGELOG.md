# Changelog

All notable changes to this project are documented here. This file follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/). The release workflow publishes the
section for the tagged version as the GitHub release notes.

## [Unreleased]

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

[Unreleased]: https://github.com/erentaskiran/orkestra/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/erentaskiran/orkestra/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/erentaskiran/orkestra/releases/tag/v0.1.0
