<div align="center">

# orkestra

**Autonomous coding-agent loops with rules enforced in code — fresh sandboxed rounds per phase, hidden-test TDD, isolated git worktrees, and safe PR landing.**

[![tests](https://github.com/erentaskiran/orkestra/actions/workflows/test.yml/badge.svg)](https://github.com/erentaskiran/orkestra/actions/workflows/test.yml)
[![release](https://img.shields.io/github/v/release/erentaskiran/orkestra)](https://github.com/erentaskiran/orkestra/releases)
[![license: PolyForm Noncommercial](https://img.shields.io/badge/license-PolyForm%20Noncommercial%201.0.0-blue.svg)](LICENSE)
![python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen)

[Why](#why) · [How `ork loop` Works](#how-ork-loop-works) · [Security & TDD](#security-tdd-and-guardrails) · [Quick Start](#quick-start) · [Managing Loops](#managing-loops) · [Landing](#landing-prs-and-merges) · [Specs & Promises](#specs-and-promises) · [CLI Reference](#the-ork-cli) · [Interactive Skill](#interactive-skill-orkestra)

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

*(Questions from `contract`/`green`, `cannot tell` or a gap in the request from `acceptance`, budget/round caps, or guard violations park the loop for human review. When the trial merge conflicts or its suite is red, a `sync` step merges the new base into the branch and the loop goes back to `verify`, or to `green` for conflicts.)*

| Phase | Role / Step | What it does |
|---|---|---|
| `start` | Step | Creates an isolated git worktree (`ork/<job>/T<n>.<attempt>`); with `loop.suite_junit_cmd` set, also runs `SETUP` (a failure fails the step) and records the baseline suite results |
| `contract` | Read-only round | Turns the user request and brief into numbered, verifiable criteria (`K1`, `K2`, …) and manifest `deps[]` |
| `red` *(optional TDD)* | Test-only round | Writes failing visible + hidden tests (plus property tests) and applies contract `deps[]` before any implementation exists |
| `green` | Implementer round | Implements the change in the worktree; never sees hidden tests and cannot edit test or protected files |
| `verify` | Step | Checks clean tree, `EDIT`/`CREATE` scope, protected files, anti-tamper guards, diff secret scan, visible + hidden tests, optional mutation score, and each promise proof, alone in a fresh worktree; with `loop.trial_suite=ci` the job's suite is left to the PR's checks |
| `review` | Read-only round | Independent reviewer checks the diff against the contract and looks for test gaming; it must also judge a suite failure that went away on the next run, and failed GitHub checks that passed after the rerun |
| `judge` | Read-only round | Settles disputes raised by `green` or blockers once `blocked_rounds` reaches `loop.max_rounds` |
| `acceptance` *(default on)* | Read-only round | Checks end-to-end observable criteria against the user request; a criterion it cannot judge gets one more round, with the brief; when every criterion is met but the request is not, the loop parks as `request-gap` |
| `trial` *(in phase `land`)* | Step | Trial-merges onto the newest base and runs `SETUP` + suite + promise proofs there; runs again when the base moves before the merge. With `loop.trial_suite=moved` or `ci`, the trial before the push leaves `SETUP` and the suite to the PR's checks |
| `land` | Step | Runs no suite: lands what the trial passed via GitHub PR, Gitea PR, or local merge, and waits for the PR's checks and those named in `loop.ci.expect`. Failed GitHub checks are rerun once: when they pass, a `review` reads their log before the merge; when they stay red, a `green` round gets an excerpt of it |
| `distill` | Read-only round | Extracts durable lessons into `lessons.md` and `reviewer.md` for future tasks |

What it looks like in practice:

```console
$ ork loops
L1 rate-limit T1  review/running  rounds 4 (blocked 0)  sonnet/opus  12 min  $1.84  94210 tokens  last unit-start 2026-12-22 16:48  [mutation:off tdd:off]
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
- **Admission control, spend caps, and backoff:** new units wait when available RAM (below `6 GB`), free disk (below `20 GB`), or Linux memory pressure (PSI above `10`) crosses its limit. `ork loops` shows that limit and the measured value after `waiting:admission`. Slice `MemoryMax` caps the memory of all units together, and `loop.unit_memory_max` (`25%` of the machine) that of each round, step, and step command. Disk is measured where the state lives (a small `/tmp` can be below the limit). Per-round (`$5`), per-loop (`$20`), and optional daily USD/token limits cap spend; a round that was cancelled before it reported its cost counts with the full per-round cap toward the daily limit. Pending PR checks (`waiting:merge`) and provider rate limits (`waiting:provider`) back off and retry automatically; when the limit message names a reset time, no loop starts an agent round before it.
- **Dossiers, distilled memory, and follow-up claims:** every loop maintains a structured Markdown log (**dossier**) you can steer mid-run with `ork loop say`. Out-of-scope **issue claims** are verified by a read-only `claim_verify` round (private-repo issues can post automatically after the loop; public targets await `ork claim approve`), while **task claims** queue in `proposed` for `ork claim approve`. Finished loops propose distilled entries for `lessons.md` and `reviewer.md`; those you accept (`ork memory`) go into the prompts of later rounds.
- **Four-level frozen configuration:** settings resolve across **Profile** (`ork config-set`) → **Job** (`ork plan-set --loop`) → **Task** (`ork task-set --loop`) → **Start** (`ork loop start|enqueue --set`) and freeze once a loop begins. The job's `SUITE` and `SETUP` freeze too (`ork loop resume <L-id> --take-job-suite` takes the new ones). A task with a brief enters a loop only with the values its last passing `ork brief-check` saw, so set the settings that decide which checks run with `ork task-set --loop` or `ork plan-set --loop` before the brief-check, not with `--set`.

<details>
<summary>Common <code>ork loop</code> configuration keys and defaults</summary>

Inspect every key and its effective level for a task with `ork loop config <job> <n>`:

| Key | Default | Levels | Purpose |
|---|---|---|---|
| `loop.auth_token_file` | unset *(required)* | Profile | Mode-`600` OAuth token file under `~/.config/` |
| `loop.implementer.model` / `loop.reviewer.model` | `sonnet` / `opus` | P / J / T / S | Default models. When no level sets the implementer model, `green` uses the model of the task (`ork task-add --model`). `acceptance`, `judge`, and `distill` have their own keys, such as `loop.acceptance.model`, and default to `opus`; `effort` defaults to `high`; `green` moves up to `opus` after `loop.escalate_after=2` blocked rounds |
| `loop.tdd` / `loop.suite_junit_cmd` | `auto` / unset | P / J / T / S · P / J | Enables `red` phase with visible + hidden tests (`loop.hidden_ratio=0.3`) |
| `loop.test_globs` / `loop.protected_globs` | repo test & config globs | P / J | Files `green` is forbidden from editing |
| `loop.canary_template` | `pytest` | P / J | Canary test verifying the runner catches failures (`unittest` for `unittest`-only repos) |
| `loop.max_rounds` / `loop.max_total_rounds` | `3` / `12` | P / J / T / S | Blocked rounds before `judge`/park, and total round cap |
| `loop.ci.expect` / `loop.ci.missing_min` | unset / `60` | P / J / T / S | Names of checks that must appear on the PR, joined with `;`; a loop that misses one for `missing_min` minutes parks as `ci-missing` |
| `loop.trial_suite` | `always` | P / J | Where the suite runs before a merge to GitHub: `always` in every trial merge; `moved` leaves it to the checks in `loop.ci.expect` before the push; `ci` also leaves it out of `verify` (not when `loop.suite_junit_cmd` is set or the task has no `ACCEPT`). `moved` and `ci` need checks that run the whole suite on the merge commit of a `pull_request` event; ork cannot see whether they do. `moved` and `ci` also need a base branch that is never force-pushed; with any other base branch keep `always`. When a named check was skipped, the base moved, the PR changes `.github/`, or its branch also has a PR into another base, the suite runs locally before the merge; when a named check never appears, the loop parks as `ci-missing` |
| `loop.unit_memory_max` | `25%` | P / J / T / S | Memory limit of each round, step, and step command: a share of the machine, a size (`8G`, `900M`), or `none` |
| `budget.round_usd` / `budget.loop_usd` / `budget.daily_usd` | `$5` / `$20` / unset | P / J / T / S · P | Spend caps |
| `admission.min_mem_gb` / `admission.min_disk_gb` / `admission.max_psi` | `6` / `20` / `10` | Profile | Resource admission gates (`admission.slice_max=60%`) |
| `loop.max_heavy` | `1` | Profile | Max suite-running steps at once across all loops (or `none`, which also ends the wait for the next loop to merge: every loop with an open PR runs its trial at once); steps that only run promise proofs do not count |
| `admission.cpu_weight` / `admission.cpus` | `20` / unset | Profile | `ork.slice` `CPUWeight` (`1`–`10000`) and optional CPU cap in cores (`none` removes it) |
| `loop.provider_wait_max_h` / `loop.merge_wait_max_h` | `6` / `24` | P / J / T | Max automatic wait hours before parking (time while the runner is off does not count) |
| `memory.root` / `notify.cmd` | unset | Profile | Custom dossier/memory root and alert command |

</details>

---

## Quick start

### Requirements

| Requirement | Details |
|---|---|
| **OS & supervisor** | Linux with `systemd --user` and user lingering (`loginctl enable-linger "$USER"`) for `ork loop` *(core `ork` CLI also runs on macOS)* |
| **Sandboxing** | `bwrap` (bubblewrap) with user namespaces enabled, `socat` on `loop.step_path` (the `claude` Bash sandbox does not start without it), and GNU `timeout` (`/usr/bin/timeout`) |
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
python3 -I scripts/junit_unittest.py --by class - tests/*/test_*.py
```

`install.sh` symlinks `~/.claude/skills/orkestra` and `~/.claude/skills/orkestra-setup` instead of copying, so `git pull` updates in place. With the loop service installed, stop the runner before you update and start it again afterwards; when the output of `ork loop runner --units` has changed, install the units again (step 3). Upgrading from 0.5.0 or 0.6.0 takes more steps: see **Upgrading** under each newer version in [CHANGELOG.md](CHANGELOG.md).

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

`--check` probes lingering, `bwrap`, nested user namespaces, `socat`, the length of the round `TMPDIR`, token isolation, both step sandboxes (`proofs` without network, `setup` with network), and runs 8 real Claude Haiku probe rounds on a scratch repo (one per role; takes a couple of minutes and minimal tokens). It writes short-lived `.ork-probe-*` files into your home directory, `~/.claude`, `~/.config`, `~/.config/orkestra`, `/tmp`, and the ork directories. If any probe fails, the runner starts no unit until a new `--check` passes. If the `claude` binary changes later, the runner runs a detached `--check` itself and holds new units until it passes; when that check does not finish, or a provider limit stops it, the runner repeats it every hour.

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

A job needs `--repo`, `--done-cond`, and `--suite`, must be moved to `next`, and must pass `ork preflight` (which fetches origin, checks git identity and landing access, and runs `SETUP` + suite on the newest base) before its first loop starts. The repository needs at least one commit, a suite that passes and runs at least one test, and a `.gitignore` for files the suite leaves behind (such as `__pycache__/`):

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
# With --brief <file>, run `ork brief-check rate-limit 1` before starting a loop;
# --covers '<ID>=<proof>' ties the task to an approved promise (see Specs and promises).
ork preflight rate-limit

# Inspect effective settings and start immediately (prints L<id>) or enqueue
ork loop config rate-limit 1
ork loop start rate-limit 1
# Or: ork loop enqueue rate-limit 1 --prio 10 --set budget.loop_usd=10

# Optional: run one runner tick manually without the systemd daemon
# (from a timer slower than every 5 minutes, set loop.tick_s to its interval in seconds,
# or the time between two ticks counts as downtime and not toward the wait limits)
ork loop runner --once
```

---

## Managing loops

| Command | Action |
|---|---|
| `ork loops [--json]` | Lists every loop: phase, state, rounds, models, elapsed time, spend, last event |
| `ork loop show <L-id> [--json]` | Shows units (sessions, config dirs, outcomes, spend), claims, dossier path, and frozen config |
| `ork loop say <L-id> "<note>" [--by user]` | Appends a note to the dossier for subsequent rounds (recorded as the orchestrator's by default; `--by user` marks it as the user's) |
| `ork loop pause <L-id>` | Lets the active unit finish and collect, then starts no new units until resumed |
| `ork loop resume <L-id> [--phase <p>] [--add-rounds <n>] [--set <k>=<v>] [--take-job-suite]` | Resumes a paused or parked loop (on a parked loop, raises a reached round cap enough for one more round by default, or by `<n>`; `--phase` re-enters an earlier reached phase). `--set` updates `loop.round_timeout_min`, `loop.step_timeout_min`, `loop.unit_memory_max`, `loop.ci.expect`, or `loop.ci.missing_min` (also while running or waiting); `--take-job-suite` gives the loop the job's current `SUITE` and `SETUP`, which the last passing `ork brief-check` must have seen when the task has a brief (also while queued, running, or waiting) |
| `ork loop cancel <L-id>` | Stops any running unit, keeps the attempt and worktree, and marks the loop `cancelled` |
| `ork loop drain [--off]` | Stops starting queued loops while active loops finish to `done` or `parked` |
| `ork claim list\|approve\|refuse` | Reviews agent-proposed follow-up issues and tasks |
| `ork memory list\|accept\|reject` | Reviews distilled `lessons.md` and `reviewer.md` entries; `reject` also takes an accepted one back |

**Waiting vs. parked:** waits end by themselves, except `waiting:brief-check` and a wait for a new token or login. `ork loops` shows them as the state or in the brackets at the end of the line:

| Shown | The loop waits for |
|---|---|
| `waiting:admission` | RAM, disk, memory pressure, or its turn to start; the limit and the measured value follow in brackets |
| `waiting:provider` | the end of a provider limit or outage; parks after `loop.provider_wait_max_h`. When the provider refuses the agent token: a new one in `loop.auth_token_file`, without a time limit |
| `waiting:merge` | the PR's checks, the merge, or GitHub when it is down or the login of `gh` or git has ended; parks after `loop.merge_wait_max_h` |
| `waiting:deps` | the tasks named with `--after` to merge |
| `waiting:brief-check` | you: the brief or `ACCEPT` of a queued loop changed after its last passing check, so run `ork brief-check <job> <n>` |
| `heavy-wait <n> min` | a place under `loop.max_heavy`, or the merge of another loop that would make its trial useless |
| `budget-stop` | the next day, because a daily limit is reached |

**What still needs you:** a loop stops in `parked` with a `park_reason` at an open question, a gap in the request (`request-gap`), a budget or round cap, a repeated error, a guard violation, an expected check that never appeared (`ci-missing`), or a landing failure. Inspect `ork loop show <L-id>` and the dossier, add guidance with `ork loop say`, and continue with `ork loop resume <L-id>`. A loop that parked because units were lost, a provider limit lasted too long, the network or the forge login failed in a `start` or `sync` step, or `ork.db` was locked for a moment (`loop-error`) resumes by itself, at most five times; `ork loop cancel` or `ork loop drain` stops that. Also yours: a new agent token or forge login, approving claims, promises, and memory entries, a task for a `broken` promise, and restoring a damaged `ork.db`. Set `notify.cmd` to hear of parks, broken promises, and waits over `notify.wait_hours` (`2`).

---

## Landing (PRs and merges)

`ork` supports three landing modes per job, auto-detected by `ork plan-set <job> --repo <path>` (override with `--landing pr|gitea|local`):

| Mode | Auto-detected when | How `ork land <attempt>` lands |
|---|---|---|
| `pr` | `origin` is `github.com` and `gh` is authenticated | Trial-merges onto newest base with `SETUP` + suite + promise proofs in a throwaway worktree, pushes branch, opens PR, and checks CI once: refuses red checks and a PR into another base than the job's (exit `1`), leaves the PR `pr_open` if checks or any `loop.ci.expect` check are pending (retried by `ork loop`'s `waiting:merge` or settled via `ork reconcile`), and merges with `--match-head-commit` once all checks pass (falling back to `--auto` only if GitHub queues it) |
| `gitea` | Non-GitHub host answers `/api/v1/version` as Gitea | Uses Python's stdlib REST client; runs trial merge + suite + promise proofs, opens PR, verifies commit statuses (including `loop.ci.expect`) and required reviews on the verified head directly, and merges only that commit (no Gitea auto-merge, rejects `--squash`) |
| `local` | Neither GitHub (`gh`) nor Gitea is configured | Runs trial merge + suite + promise proofs, then merges directly with `git merge --no-ff` into the local base branch; it does not push |

`ork land` lands only an approved attempt, or on Gitea one whose PR is already open (exit `3` otherwise), and `ork reconcile` merges only an open PR whose attempt is still approved. When a later review or acceptance of the loop does not pass, the attempt loses its approval: the PR stays open, both commands say why, and the next pass approves it again. See [Limitations](#limitations) for `ork loop resume --phase land`.

The table describes `ork land` by hand. Loops run the same checks as separate `trial` and `land` steps, and `loop.trial_suite` applies only to them.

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
- **Merge gates:** at least one non-ignored status must be posted on the verified head, every non-ignored status must be `success`, every name in `loop.ci.expect` must have a status, and every user in `GITEA_REVIEWERS` must have reviewed that exact commit.
- Run `ork pr <attempt> [--wait]` to inspect or poll Gitea PR statuses and reviews (`ORK_POLL_SECONDS`, default `30`s; `--timeout`, default `3600`s). Re-run `ork land <attempt>` once gates hold to trial-merge on the newest base and merge without opening a duplicate PR. `ork reconcile` records externally merged or closed Gitea PRs.

</details>

---

## Specs and promises

A **promise** is one user-facing outcome a repository owes—something a user would miss if it stopped holding. A **spec** holds the promises of one repository.

Use a spec when several tasks or jobs build one outcome, when an outcome must still hold after later changes, or when you want to see what is still owed. Skip it for a single fix or small feature: `ACCEPT` is enough.

With the job from the [quick start](#4-plan-a-task-and-start-a-loop):

```bash
ork spec new LOGIN --repo /path/to/repo --title "Login protection"
ork spec add LOGIN "Login returns 429 after 5 failed attempts" --why "Blocks brute-force attempts"
ork spec show LOGIN            # prints the approval code on its last line
ork spec approve LOGIN CODE    # put that code here; a promise counts only after approval
ork spec gaps /path/to/repo    # LOGIN-1 has no task yet, so this exits 1

# The brief carries the promise and its proof word for word
cat > login-limit.md <<'EOF'
ROLE: implement
TASK: The login endpoint returns 429 after 5 failed attempts.
PROMISES:
- LOGIN-1 Login returns 429 after 5 failed attempts PROOF: pytest -q tests/test_login_limit.py
EDIT: src/login.py
CREATE: tests/test_login_counter.py, tests/test_login_limit.py
ACCEPT: pytest -q tests/test_login_counter.py
EOF
ork task-add rate-limit 2 --title "Limit failed logins" --brief login-limit.md \
  --accept "pytest -q tests/test_login_counter.py" \
  --covers "LOGIN-1=pytest -q tests/test_login_limit.py"
ork brief-check rate-limit 2   # ACCEPT and the proof must fail on the base
ork spec show LOGIN            # LOGIN-1 is now "queued: rate-limit T2"
```

`EDIT` names a file that exists in your repository (`src/login.py` here); a task that only creates files still needs the line `EDIT: none`. When an earlier task creates that file, `ork brief-check` passes only after that task has merged. Instead of a command, `--covers` also takes `LOGIN-1=part` (the task only prepares the promise) or `LOGIN-1=manual` (only a person can judge it). `ork spec gaps` lists every promise that is not done, queued, or in work, and exits `1` when there is one.

A promise is marked `built` only after its task merged and its proof command—run alone in a fresh worktree after `SETUP`—failed on the base (`ork brief-check`), passed on the head (`ork verify`), and passed on the merge result (the trial merge of `ork land`, or `ork reconcile` at the merge commit).

**`built` is checked again after later merges, not before them.** When no loop needs the place, the runner runs these proofs again at the newest base; without the runner, run `ork spec recheck <repo>`. A promise that fails there is shown as `broken` and listed by `ork spec gaps`. To stop such a merge, put every proof test in the `SUITE` of every job of the repository, and not under `EDIT` of other tasks (`ork brief-check` warns).

See [references/protocol.md](references/protocol.md#8-specs-and-promises) for the full lifecycle, `drop`/`accept`/`keep`, and `PROMISES` lines in briefs.

---

## The `ork` CLI

Run `ork --help` or `ork <command> --help` for full usage and flags.

| Area | Commands |
|---|---|
| **Loop lifecycle** | `loops` `loop` (`start` `enqueue` `show` `config` `pause` `resume` `cancel` `drain` `say`) |
| **Loop runtime, claims & memory** | `loop` (`runner` `step` `event`) `claim` `memory` |
| **Plans & programs** | `plan-new` `plan-set` `plan-move` `plans` `plan-show` `decide` `note` `note-close` `program-new` `program-show` `followups` |
| **Tasks & preflight** | `task-add` `task-set` `ready` `uses` `preflight` `brief-check` |
| **Specs & promises** | `spec` (`new` `add` `drop` `accept` `keep` `approve` `show` `gaps` `recheck`) `task-add --covers` |
| **Attempts & gates** | `attempt-new` `attempt-set` `attempt-show` `dispatch` `verify` `review` |
| **Landing & cleanup** | `land` `pr` `reconcile` `clean` `close` `discard` `cleanup` `git-credential` |
| **Runs, profile & ops** | `run-start` `run-note` `run-show` `run-end` `config-set` `config-show` `status` `log` `handoff` `watchdog` |

### Paths and environment variables

| Purpose | Default path / value | Override |
|---|---|---|
| State database | `~/.local/state/orkestra/ork.db` | `ORK_STATE` (directory) |
| Daily database backups | `~/.local/state/orkestra/backup/ork-<date>.db` *(newest 14, made by the runner)* | `ORK_STATE` |
| Worktrees | `~/.local/share/orkestra/worktrees/<repo>/<job>/T<n>.<attempt>` | `ORK_WORKTREES` |
| Stored briefs | `~/.local/share/orkestra/briefs/<job>/T<n>.md` *(or `$ORK_STATE/briefs` when `ORK_STATE` is set)* | `ORK_BRIEFS` |
| Loop sessions & config dirs | `~/.local/share/orkestra-sessions` | `ORK_SESSIONS` |
| Ephemeral round caches | `~/.cache/orkestra/agent` *(or `$ORK_STATE-cache/agent` when `ORK_STATE` is set)* | `ORK_AGENT_CACHE` (not inside the state, sessions, or hidden-test directory) |
| Loop dossiers & memory | `~/.local/share/orkestra/memory/<repo>/ork` | `memory.root` / `memory.project.<repo>` |
| Loop hidden tests | `~/.local/share/orkestra-hidden/L<id>` *(or `$ORK_STATE-hidden/L<id>` when `ORK_STATE` is set)* | `ORK_HIDDEN` (under `$HOME`; must not overlap the state, sessions, or cache directory) |
| GitHub CLI binary | `gh` | `ORK_GH` |
| Gitea credentials | `~/.config/orkestra/gitea.env` | `ORK_GITEA_ENV` |
| Gitea PR poll interval | `30` seconds (`ork pr --wait`) | `ORK_POLL_SECONDS` |

### Exit codes

- `0` — command succeeded.
- `1` — a check failed (output explains why).
- `2` — invalid arguments or unknown job, task, note, attempt, or loop.
- `3` — refused by an enforced invariant (live loop, review cap, unsafe delete, unmerged tasks, invalid config level, etc.). Never work around an exit `3`.
- `65` — `ork.db` is damaged. Any command that finds the damage prints the restore steps and ends with this code, and the runner is not restarted; a command that does not touch the damaged part still works. Everything after the restored copy is lost. The runner drains the queue and pauses the loops of the copy: run `ork loop resume <L-id>` for each loop that is to go on, then `ork loop drain --off`. (Copies made by 0.6.0 or by hand lack the mark for this: run `ork loop drain` and pause their loops yourself before you start the runner.) See [references/protocol.md](references/protocol.md#9-loops).

---

## Interactive skill (`/orkestra`)

In addition to `ork loop`, this repository ships two optional agent skills built on the same `ork.db` state engine:

- **`/orkestra`** ([SKILL.md](SKILL.md)) — an interactive orchestrator skill for chat harnesses (tested end to end only on T3 Code; Claude Code, Codex, and others: [references/harnesses.md](references/harnesses.md)). It plans jobs interactively, dispatches parallel background workers in disjoint worktrees (`scripts/overlap.sh`), enforces `ork verify` and a 2-round review gate, and supports `cowork`, `plan`, `full send`, and `night` modes ([references/modes.md](references/modes.md), [references/protocol.md](references/protocol.md)).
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
4. Run python3 -I scripts/junit_unittest.py --by class - tests/*/test_*.py (it takes a few minutes) and show me the summary line.
5. Read ~/.local/share/orkestra-src/orkestra-setup/SKILL.md and follow it to configure my models, provider, and optional ork loop setup.
```

</details>

---

## Repository layout

```text
orkestra/
├── scripts/
│   ├── ork.py                the entry: starts orkloop/cli.py (stdlib)
│   ├── orkloop/              all code of ork and ork loop; __init__.py says what each module owns
│   │   ├── cli.py            the ork command: parsers and exit codes
│   │   ├── attempt/          one try at a task: worktree, verify, review, land, reconcile, cleanup
│   │   ├── brief/            brief-check and dispatch
│   │   ├── claims/           issues and tasks that rounds propose
│   │   ├── forge/            GitHub and Gitea
│   │   ├── guards/           checks of diffs, test reports, and proofs
│   │   ├── loop/             queue, phases, runner tick, waits, admission, daily copy
│   │   ├── plan/             jobs, tasks, notes, specs, status
│   │   ├── round/            one agent round: prompt, settings, launch, result
│   │   ├── sandbox/          bwrap isolation and the runner --check probes
│   │   ├── state/            ork.db, settings, integrity check
│   │   └── step/             work between rounds: start, commit, verify, trial, sync, land
│   ├── junit_unittest.py     test runner: one process per file or class, shards, JUnit report
│   ├── ratchet.py            compares a ruff report with .ruff-baseline.json (run by hand)
│   ├── check_comments.py     fails on comment lines in the code
│   ├── overlap.sh            verifies parallel briefs declare disjoint files
│   ├── snap.sh               working-tree snapshot helper
│   └── version.py            VERSION and CHANGELOG.md checks, version bump, release notes
├── references/
│   ├── loop-roles.md         role instructions for ork loop rounds (orkestra-loop-v1)
│   ├── loop-schemas/         JSON schemas for loop round results and CLI JSON output
│   ├── protocol.md           plans, model routing, briefs, message formats, specs, loops (orkestra-v4)
│   ├── modes.md              interactive modes (cowork, plan, full send, night) and short commands
│   ├── worker-rules.md       contract every interactive worker reads first
│   └── harnesses.md          harness integration for the interactive skill
├── SKILL.md                  optional interactive orchestrator skill (/orkestra)
├── orkestra-setup/
│   └── SKILL.md              interactive setup skill (/orkestra-setup)
├── tests/                    stdlib test suite: tests/<folder>/test_<module>.py for scripts/orkloop/<folder>/<module>.py
│   ├── harness.py            what the test files share; cost.json limits ork calls and new processes per class
│   ├── bin/ & doubles/       fakes of claude, systemd, and bwrap, and the tests of these fakes
│   ├── repo/ & scripts/      rules about the tree and the docs, tests of the helper scripts
│   └── live/                 release scenarios on a real host (run.sh)
├── install.sh                requirement checker and symlink installer
├── ruff.toml                 lint rules for ruff
├── VERSION & CHANGELOG.md    semantic version and release notes
└── .github/                  CI (Python 3.10–3.14), version check on pull requests, automatic releases
```

---

## Limitations

- **Linux & Claude CLI for `ork loop`.** `ork loop` requires Linux (`systemd --user` + `bwrap`) and invokes the `claude` CLI for rounds. Validate every host with `ork loop runner --check` before unattended runs.
- **A later merge can break a `built` promise.** ork finds that only after a merge that went through ork, and does not hold the merge back.
- **Resuming past a blocked review.** `ork loop resume <L-id> --phase acceptance` or `--phase land` can merge a head whose latest review blocked. Use `--phase review` or `--phase green` instead ([#494](https://github.com/erentaskiran/orkestra/issues/494)).
- **Queued auto-merges and moved Gitea PRs.** An auto-merge that a hand `ork land` queued on GitHub stays queued when a later review blocks. On Gitea, a PR can merge without a trial on the base it lands on when a person moves it or changes the job's base (`ork plan-set <job> --base <other>`); do that only while no PR is open ([#507](https://github.com/erentaskiran/orkestra/issues/507)).
- **A GitHub check that fails and passes on the rerun** is reviewed before the merge only when GitHub still has the log of the failed job; without a log the loop merges.
- **`ork loop cancel` can miss a unit that is just being started.** It prints `stopped`, and the unit still runs to its end ([#483](https://github.com/erentaskiran/orkestra/issues/483)).
- **Local state.** All orchestration state lives in one local SQLite database and does not sync across machines.

---

## Contributing & roadmap

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup, test commands, design constraints, and the automated release process. Rules that must always hold belong in `scripts/orkloop/` with tests—never only in prose.

Upcoming `ork loop` improvements and next-version work are tracked under the [`v5`](https://github.com/erentaskiran/orkestra/issues?q=is%3Aissue+is%3Aopen+label%3Av5), [`v6`](https://github.com/erentaskiran/orkestra/issues?q=is%3Aissue+is%3Aopen+label%3Av6), and [`v7`](https://github.com/erentaskiran/orkestra/issues?q=is%3Aissue+is%3Aopen+label%3Av7) issue labels.

## License

[PolyForm Noncommercial License 1.0.0](LICENSE). Personal use, research, education and use by noncommercial organizations are allowed; commercial use is not. Releases up to and including v0.4.1 were published under the MIT License and stay available under it.
