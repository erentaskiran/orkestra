<div align="center">

# orkestra

**Autonomous coding-agent loops with rules enforced in code — fresh sandboxed rounds per phase, hidden-test TDD, isolated git worktrees, and safe PR landing.**

[![tests](https://github.com/erentaskiran/orkestra/actions/workflows/test.yml/badge.svg)](https://github.com/erentaskiran/orkestra/actions/workflows/test.yml)
[![release](https://img.shields.io/github/v/release/erentaskiran/orkestra)](https://github.com/erentaskiran/orkestra/releases)
[![license: PolyForm Noncommercial](https://img.shields.io/badge/license-PolyForm%20Noncommercial%201.0.0-blue.svg)](LICENSE)
![python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen)

[Why](#why) · [How `ork loop` Works](#how-ork-loop-works) · [Security & TDD](#security-tdd-and-guardrails) · [Quick Start](#quick-start) · [Managing Loops](#managing-loops) · [Landing](#landing-prs-and-merges) · [CLI Reference](#the-ork-cli) · [Interactive Skill](#interactive-skill-orkestra)

</div>

---

## Why

Autonomous coding agents break down for structural reasons, not just prompt quality:

- **Context rot:** long `--resume` sessions accumulate stale diffs and compacted summaries until the model forgets decisions and repeats mistakes.
- **Test gaming & scope drift:** an implementer that sees all tests and holds write access to the repo edits unrelated files, weakens assertions, or fits code to known inputs.
- **Unbounded & unsandboxed runs:** agents run with full access to host credentials, sibling repos, and unlimited spend—then merge red or unreviewed branches.

**orkestra** moves the execution loop *outside* the LLM into **`ork`**—a zero-dependency Python 3.10+ CLI (`scripts/ork.py` + `scripts/orkloop/`) backed by a single local SQLite database (`ork.db`) and supervised by `systemd --user`:

- **Fresh session per phase:** every round starts clean with only its role prompt, structured contract, dossier, and worktree—zero conversation carryover.
- **Hard rules in code, not prompts:** scope boundaries, protected files, anti-tamper checks, spend caps, and PR merge gates are enforced deterministically. Violations fail (`exit 1`) or are refused (`exit 3`).
- **Isolated by construction:** every task runs in its own git worktree (`ork/<job>/T<n>.<attempt>`); every agent round and untrusted test/setup command runs inside a `bwrap` sandbox with `env -i`, private tmpfs, `--unshare-net` on proofs/tests, and FD-3 token delivery.

---

## How `ork loop` works

A `systemd --user` runner (`ork-loop-runner.service`) advances each planned task through a table-driven phase machine in `ork.db`:

```mermaid
flowchart TD
    Start["start"] --> Contract["contract"]
    Contract -- "TDD on" --> Red["red (visible + hidden tests)"]
    Red --> Green
    Contract -- "TDD off" --> Green

    subgraph Cycle["Implement & verify cycle"]
        direction LR
        Green["green"] --> Verify["verify"]
        Verify -- "pass" --> Review["review"]
        Review -- "pass (acceptance on)" --> Accept["acceptance"]
        Verify -- "fail" --> Green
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
    Land --> Distill["distill"] --> Done["done"]
```

*(Questions from `contract`/`green`, `cannot tell` from `acceptance`, budget/round caps, or guard violations park the loop for human review.)*

| Phase | Role / Step | What it does |
|---|---|---|
| `start` | Step | Creates an isolated git worktree (`ork/<job>/T<n>.<attempt>`) and records baseline suite results |
| `contract` | Read-only round | Turns the user request and brief into numbered, verifiable criteria (`K1`, `K2`, …) and manifest `deps[]` |
| `red` *(optional TDD)* | Test-only round | Writes failing visible + hidden tests (plus property tests) and applies contract `deps[]` before any implementation exists |
| `green` | Implementer round | Implements the change in the worktree; never sees hidden tests and cannot edit test or protected files |
| `verify` | Step | Checks clean tree, `EDIT`/`CREATE` scope, protected files, anti-tamper guards, diff secret scan, visible + hidden tests, and optional mutation score |
| `review` | Read-only round | Independent reviewer checks the diff against the contract and looks for test gaming |
| `judge` | Read-only round | Settles disputes raised by `green` or blockers once `blocked_rounds` reaches `loop.max_rounds` |
| `acceptance` *(default on)* | Read-only round | Checks end-to-end observable criteria against the user request |
| `land` | Step | Trial-merges onto the newest base with `SETUP` + suite, then lands via GitHub PR, Gitea PR, or local merge |
| `distill` | Read-only round | Extracts durable lessons into `lessons.md` and `reviewer.md` for future tasks |

What it looks like in practice:

```console
$ ork loops
L1 rate-limit T1  review/running  rounds 4 (blocked 0)  sonnet/opus  12 min  $1.84  94210 tokens  last round-start 2026-12-05T17:14:02Z
unmanaged claude processes: 0

$ ork verify rate-limit/T2.1
VERIFY FAILED
- files outside EDIT/CREATE: src/billing/invoice.py
# exit 1

$ ork loop start rate-limit 1
REFUSED: rate-limit T1 already has a live loop L1
# exit 3
```

---

## Security, TDD, and guardrails

- **Detached sandboxes & FD-3 secret isolation:** step supervisors run in `orksteps.slice` with `env -i` outside `bwrap` (for `ork.db`, git, and forge access), while every agent round and untrusted step command (`setup`, `suite`, `hidden`, `mutation`, `proofs`) executes inside a `bwrap` scope under `ork.slice` with private tmpfs `$HOME`/`/tmp`/`/run` and `--unshare-net` on non-setup steps. Active units survive runner restarts and cannot read host credentials, sibling worktrees, or `ork.db`. The agent OAuth token is handed over file descriptor 3—never appearing in `argv`, systemd unit properties, or the journal—while `ORK_ROUND` blocks mutating `ork` calls, git-config tamper detection watches `.git/config`, and diff scanning blocks secret leaks.
- **Test-first TDD with hidden tests:** when JUnit output is configured (or TDD is forced on), `red` writes visible and hidden tests (`loop.hidden_ratio=0.3`) plus optional property tests before any implementation exists. `green` never sees hidden tests and cannot touch test files (`loop.test_globs`) or protected configs, manifests, lockfiles, CI, and agent instruction files (`loop.protected_globs`). Round outputs are filtered before entering dossiers or later prompts (and rounds leaking hidden-test markers are invalidated), anti-tamper checks catch test-framework imports and frame introspection (`sys._getframe`, `inspect`, `sys.settrace`) in production code, and optional mutation testing (`loop.mutation.*`) verifies test strength.
- **Admission control, spend caps, and backoff:** new units wait when host RAM (`6 GB`), Linux memory pressure (PSI), or free disk (`20 GB`) drop below thresholds, and slice `MemoryMax` caps aggregate memory. Per-round (`$5`), per-loop (`$20`), and optional daily USD/token limits cap spend. Provider rate limits (`waiting:provider`) and pending PR checks (`waiting:merge`) back off and retry automatically.
- **Dossiers, distilled memory, and follow-up claims:** every loop maintains a structured Markdown log (**dossier**) you can steer mid-run with `ork loop say`. Out-of-scope **issue claims** are verified by a read-only `claim_verify` round (private-repo issues can post automatically after the loop; public targets await `ork claim approve`), while **task claims** queue in `proposed` for `ork claim approve`. Finished loops propose distilled entries for `lessons.md` and `reviewer.md` (`ork memory`).
- **Four-level frozen configuration:** settings resolve across **Profile** (`ork config-set`) → **Job** (`ork plan-set --loop`) → **Task** (`ork task-set --loop`) → **Start** (`ork loop start|enqueue --set`) and freeze once a loop begins.

<details>
<summary>Common <code>ork loop</code> configuration keys and defaults</summary>

Inspect every key and its effective level for a task with `ork loop config <job> <n>`:

| Key | Default | Levels | Purpose |
|---|---|---|---|
| `loop.auth_token_file` | unset *(required)* | Profile | Mode-`600` OAuth token file under `~/.config/` |
| `loop.implementer.model` / `loop.reviewer.model` | `sonnet` / `opus` | P / J / T / S | Default models (`effort` defaults to `high`; escalates `green` to `opus` after `loop.escalate_after=2` blocked rounds) |
| `loop.tdd` / `loop.suite_junit_cmd` | `auto` / unset | P / J / T / S · P / J | Enables `red` phase with visible + hidden tests (`loop.hidden_ratio=0.3`) |
| `loop.test_globs` / `loop.protected_globs` | repo test & config globs | P / J / T | Files `green` is forbidden from editing |
| `loop.canary_template` | `pytest` | P / J | Canary test verifying the runner catches failures (`unittest` for `unittest`-only repos) |
| `loop.max_rounds` / `loop.max_total_rounds` | `3` / `12` | P / J / T / S | Blocked rounds before `judge`/park, and total round cap |
| `budget.round_usd` / `budget.loop_usd` / `budget.daily_usd` | `$5` / `$20` / unset | P / J / T / S · P | Spend caps |
| `admission.min_mem_gb` / `admission.min_disk_gb` / `admission.max_psi` | `6` / `20` / `10` | Profile | Resource admission gates (`admission.slice_max=60%`) |
| `loop.provider_wait_max_h` / `loop.merge_wait_max_h` | `6` / `24` | P / J / T | Max automatic wait hours before parking |
| `memory.root` / `notify.cmd` | unset | Profile | Custom dossier/memory root and alert command |

</details>

---

## Quick start

### Requirements

| Requirement | Details |
|---|---|
| **OS & supervisor** | Linux with `systemd --user` and user lingering (`loginctl enable-linger "$USER"`) for `ork loop` *(core `ork` CLI also runs on macOS)* |
| **Sandboxing** | `bwrap` (bubblewrap) with user namespaces enabled, `socat` (Claude Code's own Bash sandbox refuses to start without it), and GNU `timeout` (`/usr/bin/timeout`) |
| **Python & git** | Python 3.10+ (standard library + `sqlite3` only), git 2.17+ (`git worktree remove`) |
| **Agent CLI** | `claude` CLI on `loop.step_path` and an OAuth token from `claude setup-token` |
| **Forge CLI** | Optional [`gh`](https://cli.github.com/) for GitHub PRs; Gitea uses Python's stdlib; otherwise merges locally |

### 1. Install

```bash
git clone https://github.com/erentaskiran/orkestra ~/.local/share/orkestra-src
cd ~/.local/share/orkestra-src
./install.sh --check
./install.sh

# Add an alias to ~/.bashrc or ~/.zshrc (or place a small wrapper in ~/.local/bin/ork)
alias ork='python3 ~/.claude/skills/orkestra/scripts/ork.py'

# Optional: run the test suite
python3 -I tests/test_ork.py
for f in tests/test_loop*.py; do python3 -I "$f" || exit 1; done
```

`install.sh` symlinks `~/.claude/skills/orkestra` and `~/.claude/skills/orkestra-setup` instead of copying, so `git pull` updates in place.

On Debian or Ubuntu, install the sandbox tools with `sudo apt install bubblewrap socat`. Ubuntu 23.10 and later set `kernel.apparmor_restrict_unprivileged_userns=1`, so an unprivileged `bwrap` fails with `setting up uid map: Permission denied`. To allow user namespaces for `bwrap` only, add an AppArmor profile:

```bash
sudo tee /etc/apparmor.d/bwrap >/dev/null <<'PROFILE'
abi <abi/4.0>,
include <tunables/global>

profile bwrap /usr/bin/bwrap flags=(unconfined) {
  userns,
  include if exists <local/bwrap>
}
PROFILE
sudo apparmor_parser -r /etc/apparmor.d/bwrap
```

### 2. Register the token and validate sandboxes

Generate an OAuth token with `claude setup-token`, store it in a mode-`600` file under `~/.config/` (paths outside `~/.config/` are refused), enable user lingering, and run the built-in sandbox probe:

```bash
install -d -m 700 ~/.config/orkestra
# Save the token from `claude setup-token` into ~/.config/orkestra/claude.token
chmod 600 ~/.config/orkestra/claude.token
ork config-set loop.auth_token_file ~/.config/orkestra/claude.token

# If `claude` lives outside ~/.local/bin:/usr/local/bin:/usr/bin:/bin (e.g. nvm/npm):
# ork config-set loop.step_path "$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:/path/to/claude/dir"

loginctl enable-linger "$USER"
ork loop runner --check
```

`--check` probes lingering, `bwrap`, nested user namespaces, `socat` on `loop.step_path`, token isolation, both step sandboxes (`proofs` without network, `setup` with network), and runs 8 real Claude Haiku probe rounds on a scratch repo (one per role; takes a couple of minutes and minimal tokens). When a probe round dies before it returns a result, its line ends with the last error line of the round's `err.log`. If any probe fails—or if the `claude` binary changes later—the runner automatically runs a detached `--check` and holds new units until it passes.

### 3. Enable the runner service

```bash
mkdir -p ~/.config/systemd/user
ork loop runner --units
# Prints BOTH ork-loop-runner.service and ork-notify@.service concatenated to stdout.
# Save each unit into its own file under ~/.config/systemd/user/, then:
systemctl --user daemon-reload
systemctl --user enable --now ork-loop-runner.service
```

*(Note: `notify.cmd` is baked into `ork-notify@.service` when `--units` runs; regenerate if you change `notify.cmd` later.)*

### 4. Plan a task and start a loop

A job needs `--repo`, `--done-cond`, and `--suite`, must be moved to `next`, and must pass `ork preflight` (which fetches origin, checks git identity and landing access, and runs `SETUP` + suite on the newest base) before its first loop starts:

```bash
# Create a job and task
ork plan-new "Add login rate limiting" --id rate-limit
ork plan-set rate-limit --repo /path/to/repo \
  --done-cond "Login endpoint returns 429 after 5 failed attempts" \
  --suite "pytest -q"

# Optional: enable JUnit-backed TDD (for unittest-only repos also set loop.canary_template=unittest)
ork plan-set rate-limit --loop 'loop.suite_junit_cmd=pytest -q --junitxml={junit}'

ork plan-move rate-limit next
ork task-add rate-limit 1 --title "Add limiter middleware" --accept "pytest -q tests/test_rate_limit.py"
ork preflight rate-limit

# Inspect effective settings and start immediately (prints L<id>) or enqueue
ork loop config rate-limit 1
ork loop start rate-limit 1
# Or: ork loop enqueue rate-limit 1 --prio 10 --set budget.loop_usd=10

# Optional: run one runner tick manually without the systemd daemon
ork loop runner --once
```

---

## Managing loops

| Command | Action |
|---|---|
| `ork loops [--json]` | Lists every loop: phase, state, rounds, models, elapsed time, spend, last event |
| `ork loop show <L-id> [--json]` | Shows units (sessions, config dirs, outcomes, spend), claims, dossier path, and frozen config |
| `ork loop say <L-id> "<note>"` | Appends a user note to the dossier for subsequent rounds |
| `ork loop pause <L-id>` | Lets the active unit finish and collect, then starts no new units until resumed |
| `ork loop resume <L-id> [--phase <p>] [--add-rounds <n>]` | Resumes a paused or parked loop (on a parked loop, raises a reached round cap enough for one more round by default, or by `<n>`; `--phase` re-enters an earlier reached phase) |
| `ork loop cancel <L-id>` | Stops any running unit, keeps the attempt and worktree, and marks the loop `cancelled` |
| `ork loop drain [--off]` | Stops starting queued loops while active loops finish to `done` or `parked` |
| `ork claim list\|approve\|refuse` | Reviews agent-proposed follow-up issues and tasks |
| `ork memory list\|accept\|reject` | Reviews distilled `lessons.md` and `reviewer.md` entries |

**Waiting vs. parked:** transient states (`waiting:admission`, `waiting:provider`, `waiting:merge`) retry automatically up to their configured limits. When a loop needs human judgment (an open question, budget/round cap, repeated error, guard violation, or landing failure), it stops in `parked` with a `park_reason`. Inspect `ork loop show <L-id>` and the dossier, add guidance with `ork loop say`, and continue with `ork loop resume <L-id>`.

---

## Landing (PRs and merges)

`ork` supports three landing modes per job, auto-detected by `ork plan-set <job> --repo <path>` (override with `--landing pr|gitea|local`):

| Mode | Auto-detected when | How `ork land <attempt>` lands |
|---|---|---|
| `pr` | `origin` is `github.com` and `gh` is authenticated | Trial-merges onto newest base with `SETUP` + suite in a throwaway worktree, pushes branch, opens PR, and checks CI once: refuses red checks (exit `1`), leaves the PR `pr_open` if checks are pending (retried by `ork loop`'s `waiting:merge` or settled via `ork reconcile`), and merges with `--match-head-commit` once all checks pass (falling back to `--auto` only if GitHub queues it) |
| `gitea` | Non-GitHub host answers `/api/v1/version` as Gitea | Uses Python's stdlib REST client; runs trial merge + suite, opens PR, verifies commit statuses and required reviews on the verified head directly, and merges only that commit (no Gitea auto-merge, rejects `--squash`) |
| `local` | Neither GitHub (`gh`) nor Gitea is configured | Runs trial merge + suite, then merges directly with `git merge --no-ff` into the local base branch |

<details>
<summary>Gitea setup and merge gates</summary>

Create `~/.config/orkestra/gitea.env` (override with `ORK_GITEA_ENV`) owned by your user with mode `0600` (otherwise `ork` refuses to read it with exit `3`):

```dotenv
GITEA_URL=https://git.example.com
GITEA_USER=your-username
GITEA_TOKEN=your-personal-access-token
# Optional comma-separated lists (both empty by default):
# GITEA_IGNORE_CHECKS=optional-check
# GITEA_REVIEWERS=reviewer1,reviewer2
```

```bash
chmod 600 ~/.config/orkestra/gitea.env
```

- `ork` never logs `GITEA_TOKEN`, never passes it in command arguments, and never writes it to git config. The token is sent only when `GITEA_URL` matches `origin`'s host.
- `ork plan-set` configures `ork.py git-credential` as a host-scoped credential helper in that repository's local git config for prompt-free HTTPS fetch/push.
- **Merge gates:** at least one non-ignored status must be posted on the verified head, every non-ignored status must be `success`, and every user in `GITEA_REVIEWERS` must have reviewed that exact commit.
- Run `ork pr <attempt> [--wait]` to inspect or poll Gitea PR statuses and reviews (`ORK_POLL_SECONDS`, default `30`s; `--timeout`, default `3600`s). Re-run `ork land <attempt>` once gates hold to trial-merge on the newest base and merge without opening a duplicate PR. `ork reconcile` records externally merged or closed Gitea PRs.

</details>

---

## The `ork` CLI

Run `ork --help` or `ork <command> --help` for full usage and flags.

| Area | Commands |
|---|---|
| **Loop lifecycle** | `loops` `loop` (`start` `enqueue` `show` `config` `pause` `resume` `cancel` `drain` `say`) |
| **Loop runtime, claims & memory** | `loop` (`runner` `step` `event`) `claim` `memory` |
| **Plans & programs** | `plan-new` `plan-set` `plan-move` `plans` `plan-show` `decide` `note` `note-close` `program-new` `program-show` `followups` |
| **Tasks & preflight** | `task-add` `task-set` `ready` `uses` `preflight` `brief-check` |
| **Attempts & gates** | `attempt-new` `attempt-set` `attempt-show` `dispatch` `verify` `review` |
| **Landing & cleanup** | `land` `pr` `reconcile` `clean` `close` `discard` `cleanup` `git-credential` |
| **Runs, profile & ops** | `run-start` `run-note` `run-show` `run-end` `config-set` `config-show` `status` `log` `handoff` `watchdog` |

### Paths and environment variables

| Purpose | Default path / value | Override |
|---|---|---|
| State database | `~/.local/state/orkestra/ork.db` | `ORK_STATE` (directory) |
| Worktrees | `~/.local/share/orkestra/worktrees/<repo>/<job>/T<n>.<attempt>` | `ORK_WORKTREES` |
| Stored briefs | `~/.local/share/orkestra/briefs/<job>/T<n>.md` *(or `$ORK_STATE/briefs` when `ORK_STATE` is set)* | `ORK_BRIEFS` |
| Loop sessions & config dirs | `~/.local/share/orkestra-sessions` *(ephemeral round caches: `~/.cache/orkestra/agent/`)* | `ORK_SESSIONS` |
| Loop dossiers & memory | `~/.local/share/orkestra/memory/<repo>/ork` | `memory.root` / `memory.project.<repo>` |
| Loop hidden tests | `~/.local/share/orkestra-hidden/L<id>` | — |
| GitHub CLI binary | `gh` | `ORK_GH` |
| Gitea credentials | `~/.config/orkestra/gitea.env` | `ORK_GITEA_ENV` |
| Gitea PR poll interval | `30` seconds (`ork pr --wait`) | `ORK_POLL_SECONDS` |

### Exit codes

- `0` — command succeeded.
- `1` — a check failed (output explains why).
- `2` — invalid arguments or unknown job, task, note, attempt, or loop.
- `3` — refused by an enforced invariant (live loop, review cap, unsafe delete, unmerged tasks, invalid config level, etc.). Never work around an exit `3`.

---

## Interactive skill (`/orkestra`)

In addition to `ork loop`, this repository ships two optional agent skills built on the same `ork.db` state engine:

- **`/orkestra`** ([SKILL.md](SKILL.md)) — an interactive orchestrator skill for chat harnesses (tested end to end on T3 Code; Claude Code, Codex, and others documented in [references/harnesses.md](references/harnesses.md)). It plans jobs interactively, dispatches parallel background workers in disjoint worktrees (`scripts/overlap.sh`), enforces `ork verify` and a 2-round review gate, and supports `cowork`, `plan`, `full send`, and `night` modes ([references/modes.md](references/modes.md), [references/protocol.md](references/protocol.md)).
- **`/orkestra-setup`** ([orkestra-setup/SKILL.md](orkestra-setup/SKILL.md)) — detects your harness, providers, landing access, and Linux `ork loop` readiness, then saves your profile into `ork.db` (`ork config-set`) without editing skill files.

<details>
<summary>Installer options and agent-assisted skill install</summary>

`install.sh` flags:
- `./install.sh` — links into `~/.claude/skills`.
- `./install.sh --all` — also links into `~/.agents/skills` and `~/.codex/skills` when they exist.
- `./install.sh --dir <path>` — links only into `<path>` instead of `~/.claude/skills` (repeatable).
- `./install.sh --uninstall` — removes symlinks created by `install.sh` (pass the same flags used at install).

To have a coding agent install the skills and run `/orkestra-setup` for you:

```text
Install the orkestra skill from https://github.com/erentaskiran/orkestra:
1. Clone it to ~/.local/share/orkestra-src (or run git pull if it is already cloned there).
2. Run ./install.sh --check and show me the output. If a required item is missing, stop and tell me how to install it on this OS.
3. Run ./install.sh (add --all if I also use Codex or ~/.agents/skills).
4. Run python3 -I tests/test_ork.py and show me the summary line.
5. Read ~/.local/share/orkestra-src/orkestra-setup/SKILL.md and follow it to configure my models, provider, and optional ork loop setup.
```

</details>

---

## Repository layout

```text
orkestra/
├── scripts/
│   ├── ork.py                core state, git, PR/Gitea landing, and CLI wiring (stdlib)
│   ├── orkloop/              ork loop package: runner, phase machine, bwrap, TDD, dossiers, claims
│   ├── overlap.sh            verifies parallel briefs declare disjoint files
│   ├── snap.sh               working-tree snapshot helper
│   └── version.py            automated PR versioning and changelog management
├── references/
│   ├── loop-roles.md         role instructions for ork loop rounds (orkestra-loop-v1)
│   ├── loop-schemas/         JSON schemas for loop round results and CLI JSON output
│   ├── protocol.md           plans, model routing, briefs, message formats (orkestra-v4)
│   ├── modes.md              interactive modes (cowork, plan, full send, night) and short commands
│   ├── worker-rules.md       contract every interactive worker reads first
│   └── harnesses.md          harness integration for the interactive skill
├── SKILL.md                  optional interactive orchestrator skill (/orkestra)
├── orkestra-setup/
│   └── SKILL.md              interactive setup skill (/orkestra-setup)
├── tests/                    stdlib test suite (test_ork, test_loop*, test_version) + fakes (tests/bin/)
├── install.sh                requirement checker and symlink installer
├── VERSION & CHANGELOG.md    semantic version and release notes
└── .github/                  CI (Python 3.10–3.14), PR version bumps, automatic releases
```

---

## Limitations

- **Linux & Claude CLI for `ork loop`.** `ork loop` requires Linux (`systemd --user` + `bwrap`) and currently invokes the `claude` CLI for rounds. It is in its first live release—validate every host with `ork loop runner --check` before unattended runs.
- **GitHub and Gitea PRs only.** Other git remotes land via local merge into the base branch.
- **Local state.** All orchestration state lives in one local SQLite database and does not sync across machines.
- **Interactive skill harness coverage.** `/orkestra` is verified end to end on T3 Code; other harnesses are documented in [references/harnesses.md](references/harnesses.md) but not yet verified end to end.

---

## Contributing & roadmap

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup, test commands, design constraints, and the automated release process. Rules that must always hold belong in `scripts/ork.py` or `scripts/orkloop/` with tests—never only in prose.

Upcoming `ork loop` improvements and next-version work are tracked under the [`v2`](https://github.com/erentaskiran/orkestra/issues?q=is%3Aissue+is%3Aopen+label%3Av2) issue label.

## License

[PolyForm Noncommercial License 1.0.0](LICENSE). Personal use, research, education and use by noncommercial organizations are allowed; commercial use is not. Releases up to and including v0.4.1 were published under the MIT License and stay available under it.
