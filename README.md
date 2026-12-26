# orkestra

[![tests](https://github.com/erentaskiran/orkestra/actions/workflows/test.yml/badge.svg)](https://github.com/erentaskiran/orkestra/actions/workflows/test.yml) [![release](https://img.shields.io/github/v/release/erentaskiran/orkestra)](https://github.com/erentaskiran/orkestra/releases) [![license](https://img.shields.io/badge/license-PolyForm%20Noncommercial-blue)](LICENSE)

**An autonomous development loop for coding agents.** Give it a task. Get back a tested, reviewed and merged pull request.

## About

Coding agents make you choose: watch every step, or take their word for it. orkestra removes that choice. It runs the `claude` CLI on Linux in a loop where no agent approves its own work. The loop merges a change only after it passes the tests, a review and the pull request's own checks.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/window-river-dark.png">
    <img src="docs/images/window-river-light.png" width="860" alt="The window of ork. Left of a line that stands for now, each line of code is a string: it leaves main, gets darker with each proof, and dives back into main when it is merged. Right of the line one work asks for a decision with two numbered answers, and four others are at work, one with two failing tests.">
  </picture>
</p>
<p align="center"><em>Each string is one line of code, from its birth to its proof. The black field is all that needs you.</em></p>

## Why orkestra?

**Independent.** The agent that writes the code never reviews it. Every agent step starts in a fresh session.

**Enforced.** Rules live in code, not in prompts. Protected files, known secret formats and files outside a task's stated scope stop the change.

**Verified.** orkestra runs the tests itself, tries the change on the latest version of the base branch, and merges the exact commit it checked.

**Unattended.** It waits through rate limits and most outages. When it needs a decision, it stops, keeps the work and tells you why.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/loop-dark.svg">
    <img src="docs/images/loop-light.svg" width="520" alt="Log of one real loop: an agent writes the change, ork runs the tests, a second agent finds a bug the tests missed, a fresh agent fixes it, and pull request 459 is merged after 46 minutes and 4.98 dollars.">
  </picture>
</p>
<p align="center"><em>One real run on this repository: the reviewing agent found a bug that all tests had missed (<a href="https://github.com/erentaskiran/orkestra/pull/459">PR #459</a>).</em></p>

## Quick start

**With a window.** Take the `.deb`, `.rpm` or `.tar.gz` from the [releases](https://github.com/erentaskiran/orkestra/releases). It brings ork along, and leads from an empty machine to the first task ([install and remove](docs/desktop.md)). Then you see live what every agent writes, answer with one key, and stop everything with three.

**In a terminal.** Requires Linux with systemd, `bwrap` (bubblewrap), `socat`, git 2.31+, Python 3.10+, and the [`claude` CLI](https://code.claude.com/docs/en/setup) with a Claude account. You only need `gh` (logged in) for GitHub pull requests; without it, `ork` merges locally. By default, no work starts below 6 GB of free memory or 20 GB of free disk.

```bash
git clone https://github.com/erentaskiran/orkestra ~/.local/share/orkestra-src
cd ~/.local/share/orkestra-src && ./install.sh
alias ork='python3 ~/.local/share/orkestra-src/cli/ork.py'   # put this line into ~/.bashrc too
```

Give it a token and test the sandbox (this runs 10 short sessions on Claude Haiku and takes a couple of minutes):

```bash
mkdir -p ~/.config/orkestra
claude setup-token                      # prints a token
(umask 077; cat > ~/.config/orkestra/claude.token)   # paste it, Enter, Ctrl-D
ork config-set loop.auth_token_file ~/.config/orkestra/claude.token
loginctl enable-linger "$USER"          # the check needs it; work goes on while you are logged out
ork loop runner --check
```

Start your first task in a repository with at least one commit and a passing test suite:

```bash
ork plan-new "Login rate limit" --id rate-limit --repo ~/code/myapp --suite "pytest -q"
ork plan-set rate-limit --done-cond "Login returns 429 after 5 failed attempts"
ork plan-move rate-limit next
ork preflight rate-limit                # runs your suite once on the newest base
ork task-add rate-limit 1 --title "After 5 wrong passwords in a row, login returns 429 for that user until the app restarts; add tests" \
  --accept "pytest -q tests/test_rate_limit.py"   # the agent writes this file
ork loop start rate-limit 1             # the runner picks it up
# The next command ends with a real merge into your base branch.
ork loop runner                         # does the work; Ctrl-C stops it, the next start goes on
```

Tests run in fresh copies of the repository, without untracked folders such as `node_modules` or `.venv`. If yours need them, set a setup command before `ork preflight`: `ork plan-set rate-limit --setup "npm ci"`. The loop does not see an activated virtual environment either: for Python, let the setup command make `.venv`, and call `.venv/bin/pytest` in `--suite` and `--accept` ([example](docs/setup.md#a-python-virtual-environment)).

Without a pull request, `ork` merges into your own checkout. Commit or remove your own changes there and stay on the base branch; otherwise the loop waits with the merge and tells you.

### From a GitHub issue

When the job lands with GitHub pull requests, a small bug needs no task text. ork writes the brief and the acceptance test itself, and has a second agent attack both before any code is written:

```bash
ork issue 42 --job rate-limit           # an open issue that you opened
ork issue --new --job rate-limit < bug.txt   # or: open the issue from a text, first line = title
```

`ork issue` only queues the loop; the runner (`ork loop runner`) does the work. It asks on the issue when something is unclear, goes on after your answer, and comments there when the change is merged. `ork issue watch rate-limit on` takes your new issues by itself. In the window, `n` does the same: type a sentence or the number of an issue. This is a trial; see [Operations](docs/operations.md#steering-a-loop).

Run `ork loops` in a second terminal to see what the loop is doing, or open the [desktop window](docs/desktop.md). To run it as a background service, see [docs/setup.md](docs/setup.md); for a longer task written in a text file (`--brief`), see [docs/specs.md#example](docs/specs.md#example).

## How it works

```mermaid
flowchart LR
  W["Write"] --> C["Check"] --> R["Review"] --> M["Merge"]
  R -->|fail| W
```

Before writing, an agent turns the task into criteria. After the review, another agent checks the result against your request. Work that fails a check or a review goes back to writing.

Agents run in a bubblewrap sandbox without your home directory. By default, spending is capped at $5 per session and $20 per task, counted at API prices. A loop that keeps failing, reaches a limit or has a question stops instead of merging.

## Limits

- Linux with systemd and the `claude` CLI only.
- Used almost only on this repository: 345 of its first 428 merged pull requests came from its own loops, and only 3 loops have finished on another repository ([how counted](docs/numbers.md)).
- Only as good as your tests: without a suite you trust, its judgment has little to stand on.
- Does not recover from every failure, and has known gaps; see [docs/limits.md](docs/limits.md).

## Documentation

- [Desktop window](docs/desktop.md): install it, read it, and all keys.
- [How it works](docs/how-it-works.md): stages, sandboxing and review checks.
- [Configuration](docs/configuration.md): models, spend caps and runner settings.
- [Operations](docs/operations.md): waiting, stopping and what needs your input.
- [Landing](docs/landing.md): GitHub, Gitea and local merges.
- [CLI reference](docs/cli.md): commands and flags.
- [Interactive skill](docs/interactive-skill.md): optional `/orkestra` chat skill for planning tasks with an agent.

See [docs/README.md](docs/README.md) for all pages and [CONTRIBUTING.md](CONTRIBUTING.md) to contribute.

## License

Licensed under the [PolyForm Noncommercial License](LICENSE) (no commercial use). Releases up to and including v0.4.1 were published under the MIT License and remain available under it.
