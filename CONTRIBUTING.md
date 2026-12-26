# Contributing

Contributions are welcome. orkestra stays small and predictable by keeping hard rules in code and avoiding unnecessary dependencies.

Each product has a folder of its own with its code and its tests: `cli/` is the `ork` command and the loop, in Python. The skills for chat agents are in `skills/`, and `tools/` is for people who work on this repository. The [repository layout](docs/repository.md) shows where the code is.

## Development setup and checks

Clone the repository and verify the baseline checks before making changes:

```bash
./install.sh --check
bash -n install.sh skills/orkestra/scripts/snap.sh skills/orkestra/scripts/overlap.sh
python3 -I tools/junit_unittest.py --by class - cli/tests/*/test_*.py
```

The last line runs the whole suite, one process per test class, and takes a few minutes; `--jobs N` limits how many run at once. While you work, run only the tests you need: `python3 -I cli/tests/step/test_land.py Land -v`. The tests fork `ork.py` from a prepared process; `ORK_TEST_SPAWN=1` starts it as a new process each time.

Code carries no comment lines and no trailing comments (a shebang is not a comment); `tools/check_comments.py` checks this and `cli/tests/repo/test_comments.py` runs it over the repo. Turn on the pre-commit hook with `git config core.hooksPath .githooks`.

`.githooks/pre-commit` is the one place that says which quick checks run: every `tools/check_*.py` on the staged files, then `tools/ratchet.py`, which runs ruff with `ruff.toml` and fails for each new finding since the last commit. The size of a function (complexity, branches, statements) is only reported (`SIZE` lines) and stops nothing. It needs the ruff version that `tools/ratchet.py` names and prints how to install it. `ork loop` runs the same file in its sandbox with a base commit as its argument (`loop.quick_check`). A new check script prints its findings, exits 1 for them, and takes `--staged` or a list of files.

CI runs `bash -n install.sh skills/orkestra/scripts/snap.sh skills/orkestra/scripts/overlap.sh` and the suite on Ubuntu, split into six jobs per Python version (`cli (3.14) 1/6`). A pull request is tested on Python 3.10 and 3.14, and the files that `cli-spawn` in `.github/workflows/test.yml` lists (they run most `ork.py` commands) once more with `ORK_TEST_SPAWN=1` (check `cli-spawn`). A push to `main` is tested on 3.10, 3.11, 3.12, 3.13 and 3.14, and the whole suite once more with `ORK_TEST_SPAWN=1`. While a run on `main` is going, only the newest push waits for its turn, so a commit between two merges can end without a run. For a failed `tests` run on `main` the maintainer opens an issue.

A change below `desktop/` runs `.github/workflows/desktop.yml` too: `cargo fmt --check`, clippy without warnings and `cargo test`, with the Rust version of `desktop/rust-toolchain.toml`.

A change below `blood/` runs `.github/workflows/blood.yml`: it builds and tests `ork-read` and the painter with the pinned compiler and keeps them as an artifact. [blood/README.md](blood/README.md) says how to do the same here and how to change the pin.

To try the packages of the window before a release, start the workflow `desktop-package` by hand on your branch: `gh workflow run desktop-package.yml --ref <branch>`. It builds them, installs, starts and removes them on five systems, and keeps them as an artifact of the run. It has no right to publish. [desktop/NOTES.md](desktop/NOTES.md#package) has the same for your own machine.

The names of a CI job start with the folder it tests, such as `cli`. A new product gets jobs, checks and rules of its own beside these.

An `ork loop` job that works on this repository needs settings with these paths:

```bash
ork plan-set <job> --suite "python3 -I tools/junit_unittest.py --by class --jobs 8 - cli/tests/*/test_*.py"
ork plan-set <job> --loop "loop.quick_check=.githooks/pre-commit {base}"
```

With `loop.ci.expect`, name the checks as a pull request shows them.

## Design constraints of `cli/`

- `cli/ork.py` and the `cli/orkloop/` package use only the Python standard library (no external dependencies). `cli/ork.py` is only the entry; the code is in the folders of `cli/orkloop/`, and its `__init__.py` has one line per module. No module imports `ork`. A test file imports `harness` and no other test file; `cli/tests/<folder>/test_<module>.py` tests `cli/orkloop/<folder>/<module>.py`. `cli/tests/repo/` holds the rules about the tree and the docs.
- Any invariant that must not be broken (merge preconditions, review round limits, scope checks, cleanup guards, loop phase and sandbox rules) goes in `cli/orkloop/` with a test proving the refusal (exit `3`) or failure (exit `1`). Prose in `SKILL.md` alone is not enough because agents forget prose.

## Where changes belong

| Change | Location | Notes |
|---|---|---|
| Enforced state, git, PR, or cleanup rules | `cli/orkloop/`, `cli/tests/<folder>/test_<module>.py` | Add a test covering both pass and refusal or failure paths |
| `ork loop` runner, phase machine, sandboxing, TDD, claims, and dossiers | `cli/orkloop/`, `cli/tests/<folder>/test_<module>.py` | Keep a command's `args_` function beside its `cmd_` function, and keep `cli/references/loop-roles.md` and `cli/references/loop-schemas/` aligned |
| Orchestrator workflow, modes, or templates | `skills/orkestra/`: `SKILL.md`, `modes.md`, `protocol.md` | Keep command names and flags aligned with `cli/ork.py` |
| Worker rules or report schema | `skills/orkestra/references/worker-rules.md` | Report format changes require a protocol version bump: update `orkestra-v4` together in `protocol.md`, `worker-rules.md`, `SKILL.md` and `PROTOCOL` in `cli/orkloop/` |
| Agent harness support | `skills/orkestra/references/harnesses.md` | State explicitly whether the harness was tested end to end |
| Checks, test runner, release script | `tools/`, `cli/tests/scripts/` | `.githooks/pre-commit` says which quick checks run |
| Installer or shell helpers | `install.sh`, `skills/orkestra/scripts/` | Check syntax with `bash -n` |

## Pull requests

- Keep each pull request focused on one topic.
- Explain what changed, why, and the exact commands you ran to verify it.
- Include `Fixes #n` in the description when fixing an issue so the release PR can list it.
- Do not edit `VERSION` or `CHANGELOG.md`; only the maintainer's release PR updates them (see [Releases](#releases)).

## Releases

Ordinary pull requests (features and fixes) do not touch `VERSION` or `CHANGELOG.md`; nobody adds `## [Unreleased]` entries. A release is cut only by a deliberate release pull request to `main` made by the maintainer; nobody tags by hand.

1. The maintainer opens a release pull request to `main` that bumps `VERSION` (major, minor, or patch relative to `main`'s `VERSION`) and adds a `## [x.y.z] - YYYY-MM-DD` section to `CHANGELOG.md` written from the pull requests merged since the last release (they say `Fixes #n`).
2. Before that pull request is merged, the newest commit of `main` has a green `tests` run: `gh run list --workflow test.yml --event push --commit "$(git ls-remote origin refs/heads/main | cut -f1)"`. A failed run gets an issue and a fix first; a cancelled one is run again.
3. The `version` workflow (`.github/workflows/version.yml`) runs `python3 tools/version.py pr --base <main's VERSION>` on every pull request to `main`. It only checks and never commits to a PR branch: `VERSION` equal to `main`'s passes (no bump, no `CHANGELOG.md` change expected); `VERSION` above `main`'s passes only when `CHANGELOG.md` has a non-empty section for that version; `VERSION` below `main`'s fails. Contributors can run the same command locally before opening a PR.
4. After the release pull request is merged, the release workflow (`.github/workflows/release.yml`) sees a `VERSION` that has no tag yet, runs the tests, takes the release notes from that version's `CHANGELOG.md` section (`python3 tools/version.py notes <x.y.z>`), builds a `.tar.gz` with `tools/archive.sh` and the packages of the desktop window, both with the reader that `blood.yml` built in the same run, and publishes them with `SHA256SUMS` as the GitHub release with the `v<x.y.z>` tag. When one of these steps fails, there is no release. A start by hand on another branch than `main` does nothing. Merges that do not change `VERSION` release nothing.

After a half failed release, merge nothing before it is repaired, because the next push to `main` would be released under that version. Delete the draft release if there is one, then run the failed jobs again: `gh run rerun <run> --failed`.

`release.yml`, `desktop-package.yml` and `blood.yml` name actions by commit and images by digest; nothing updates them by itself. Before a release, look for newer ones with `gh api repos/actions/checkout/commits/v4 --jq .sha` and `docker buildx imagetools inspect ubuntu:22.04`, and change the version in the name of the step too. Rust and nfpm stand with their SHA-256 in `desktop/package/ubuntu.sh`, the compiler of Blood in `blood/pins`.

## Roadmap

Planned work on `ork loop` and the next versions has the issue labels [`v5`](https://github.com/erentaskiran/orkestra/issues?q=is%3Aissue+is%3Aopen+label%3Av5), [`v6`](https://github.com/erentaskiran/orkestra/issues?q=is%3Aissue+is%3Aopen+label%3Av6) and [`v7`](https://github.com/erentaskiran/orkestra/issues?q=is%3Aissue+is%3Aopen+label%3Av7).

## Reporting bugs

Open an issue with:

- The command that failed, its full output, and its exit code.
- Output from `python3 ~/.local/share/orkestra-src/cli/ork.py status` and `python3 ~/.local/share/orkestra-src/cli/ork.py log -n 50` (they contain no secrets, but review them for local paths you would rather redact).
- Your OS, Python version, git version, agent harness, and model.
