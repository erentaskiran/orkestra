<div align="center">

# orkestra

**Put coding-agent rules in code, not prompts — isolated git worktrees, enforced review gates, safe PR landing, and headless sandboxed task loops.**

[![tests](https://github.com/erentaskiran/orkestra/actions/workflows/test.yml/badge.svg)](https://github.com/erentaskiran/orkestra/actions/workflows/test.yml)
[![release](https://img.shields.io/github/v/release/erentaskiran/orkestra)](https://github.com/erentaskiran/orkestra/releases)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen)

[Why](#why) · [Two Execution Modes](#interactive-vs-headless) · [How It Works](#how-it-works) · [Install](#install) · [Interactive Mode](#interactive-orchestration) · [`ork loop`](#headless-execution-ork-loop) · [Landing](#landing-prs-and-merges) · [CLI Reference](#the-ork-cli)

</div>

---

## Why

Coding agents break down in two predictable ways:

- **One agent does everything:** your conversation fills up with file reads, test logs, and branch juggling, and context compaction erases earlier decisions.
- **Many agents run ad hoc:** workers collide on the same files, ignore prior decisions, skip verification, and merge unreviewed changes.

**orkestra** separates *judgment* from *mechanics*, and moves every hard rule from prose into code. Every gate in `ork` exists because prompt instructions fade after context compaction in long multi-PR runs.

- **One zero-dependency engine (`ork`):** a Python 3.10+ standard-library CLI (`scripts/ork.py` + `scripts/orkloop/`) backed by a single local SQLite database (`ork.db`). Plans, numbered decisions, briefs, worktrees, scope/test verification, review round caps, landing, and cleanup live in code. When an invariant is violated, `ork` refuses with exit code `3`.
- **Two execution models on the same state:** orchestrate parallel background workers interactively through `/orkestra`, or hand planned tasks to `ork loop` for fully headless, sandboxed execution under `systemd --user`.

### Interactive vs. headless

Both modes operate on the same `ork.db` plans, tasks, decisions, and `ork land` gates—you can plan interactively and execute headlessly.

| | Interactive (`/orkestra`) | Headless (`ork loop`) |
|---|---|---|
| **How you run it** | Chat session in your coding agent harness | Background `systemd --user` runner |
| **Best for** | Pairing, open-ended design, interactive `night` queues | Hands-off, unattended per-task execution with fresh sessions |
| **Isolation** | Isolated git worktree per attempt | Git worktree + `bwrap` sandbox + `--unshare-net` + FD-3 token |
| **Verification & TDD** | Brief `ACCEPT` check + test suite + bounded review | Optional test-first `red` phase with hidden tests, anti-tamper, judge, and acceptance |
| **Platform** | macOS or Linux + skill-capable agent harness | Linux (`systemd --user`, `bwrap`) + `claude` CLI |

---

## How it works

Every job starts as a plan in `ork.db` containing a repository, an optional per-worktree bootstrap command (`SETUP`, e.g. `pnpm install`), a full test suite (`SUITE`), a done condition, numbered decisions (`D1`, `D2`, …), and tasks. Related jobs can be grouped into a **program** (`P1`, `P2`, …) that shares decisions and orders jobs with `--after-jobs`.

Each task has a **brief**—a scoped contract specifying context, exact `EDIT`/`CREATE` paths, referenced decisions, and a falsifiable `ACCEPT` command that fails before the fix and passes after.

```mermaid
flowchart LR
    Plan["Plan & decisions<br/>(ork.db)"] --> Pre["ork preflight<br/>& brief-check"]
    Pre --> Ready["ork ready<br/>disjoint wave"]
    Ready --> Work["Isolated worktree<br/>(attempt / fix)"]
    Work --> Verify["ork verify<br/>scope, ACCEPT & suite"]
    Verify --> Review["Independent review<br/>(max 2 rounds)"]
    Review -- "blocked (round 1)" --> Work
    Review -- "pass" --> Land["ork land<br/>trial merge & PR"]
    Land --> Clean["ork clean"]
    Clean -- "next wave" --> Ready
    Clean -- "all merged" --> Close["ork close<br/>proof on base"]
```

- **Isolation by default:** every attempt gets its own branch (`ork/<job>/T<n>.<attempt>`) and git worktree under `~/.local/share/orkestra/worktrees`.
- **Safe parallelism:** independent tasks run concurrently with no fixed cap. Before dispatching a wave in the same repository, `scripts/overlap.sh` verifies that briefs declare disjoint files; tasks touching shared files are ordered with `--after`. A job's first task runs alone as a **pilot** so brief defects surface before fanning out.
- **Compaction-proof state:** briefs are stored in SQLite and mirrored to `~/.local/share/orkestra/briefs`, so reboots and compacted sessions lose nothing.

### What `ork` enforces in code

| Gate | Enforced invariant |
|---|---|
| **Preflight & briefs** | `ork preflight` fetches origin, flags base drift touching task paths, checks git identity and landing access, and runs `SETUP` + suite on the newest base. `ork brief-check` validates `EDIT`/`CREATE` paths, referenced decisions, and confirms `ACCEPT` currently fails on the base. |
| **Verification** | `ork verify` rejects dirty worktrees, edits outside `EDIT`/`CREATE`, stray writes to your parent checkout, failing `ACCEPT` or suite runs, and oversized direct orchestrator edits (small `--collapse` edits ≤ 40 lines; post-review fixes ≤ 10 lines). |
| **Review gate** | Every implementation task requires an independent review dispatch at the verified commit (`ork land` refuses undispatched attempts unless collapsed). Capped at 2 rounds (3rd refused). Any new commit after verification requires a fresh `ork verify` and review. Waivers require `--dangerously-skip-review --reason` and stay visible in status and closing cards. |
| **Safe landing & close** | `ork land` trial-merges onto the newest base with `SETUP` + suite in a throwaway worktree before touching remotes or base branches, and refuses red CI checks. `ork close` refuses while non-blocking review findings (**follow-ups**) remain untriaged (`ork followups --promote` or `ork note-close`). |
| **Cleanup & recovery** | `ork` removes only worktrees and branches it created, only after merge or confirmed discard, and never with uncommitted or unrecorded commits. `ork reconcile` settles external PR merges and crashed attempts; `ork handoff` rebuilds full state after compaction; `ork watchdog` alerts on stalled runs. |

What a refusal looks like in practice:

```console
$ ork verify rate-limit/T2.1
VERIFY FAILED
- files outside EDIT/CREATE: src/billing/invoice.py
# exit 1

$ ork review rate-limit/T2.1 --verdict block --blockers 1 --thread w_9f3a
REFUSED: round limit: this attempt already had 2 review rounds. Cowork: ask the user (merge + follow-up / fix yourself / drop). Night: park it.
# exit 3
```

---

## Requirements

| Scope | Requirement | Details |
|---|---|---|
| **Core** | OS | Linux or macOS (`fcntl` locking, `bash` + symlinks) |
| **Core** | Python & git | Python 3.10+ (standard library + `sqlite3` only), git 2.17+ (`git worktree remove`) |
| **Core** | Forge CLI | Optional [`gh`](https://cli.github.com/) for GitHub PRs; Gitea uses Python's stdlib; otherwise merges locally |
| **Core** | Agent harness | Skill loading + background workers with model selection (see [references/harnesses.md](references/harnesses.md)) |
| **`ork loop`** | Linux runtime | `systemd --user` with lingering (`loginctl enable-linger "$USER"`), `bwrap` (bubblewrap) with user namespaces, GNU `timeout`, and the `claude` CLI |

---

## Install

### Option 1: Let your agent install it

Paste this prompt into a coding agent with shell access:

```text
Install the orkestra skill from https://github.com/erentaskiran/orkestra:
1. Clone it to ~/.local/share/orkestra-src (or run git pull if it is already cloned there).
2. Run ./install.sh --check and show me the output. If a required item is missing, stop and tell me how to install it on this OS.
3. Run ./install.sh (add --all if I also use Codex or ~/.agents/skills).
4. Run python3 -I tests/test_ork.py and show me the summary line.
5. Run python3 ~/.claude/skills/orkestra/scripts/ork.py --help to confirm the link works.
6. If gh is not logged in, tell me that orkestra will merge locally (unless Gitea is configured) until I run gh auth login.
7. Read ~/.local/share/orkestra-src/orkestra-setup/SKILL.md and follow it to configure my models, provider, and optional ork loop setup.
Then tell me in three lines how to start: open my project, run /orkestra, and describe the job.
```

### Option 2: Manual install

```bash
git clone https://github.com/erentaskiran/orkestra ~/.local/share/orkestra-src
cd ~/.local/share/orkestra-src
./install.sh --check
./install.sh
python3 -I tests/test_ork.py
# Optional: run the ork loop test suite as well
for f in tests/test_loop*.py; do python3 -I "$f" || exit 1; done
```

Start a new agent session so it loads the skills, then run `/orkestra-setup` once.

`install.sh` creates symlinks at `~/.claude/skills/orkestra` and `~/.claude/skills/orkestra-setup` rather than copying files, so `git pull` updates the installed skills in place. Existing real directories are never overwritten.

- `./install.sh --all` — also links into `~/.agents/skills` and `~/.codex/skills` when they exist.
- `./install.sh --dir <path>` — links only into `<path>` instead of `~/.claude/skills` (repeatable).
- `./install.sh --uninstall` — removes symlinks created by `install.sh` (pass the same flags used at install).

> **Tip:** Examples below use `ork` as shorthand for `python3 ~/.claude/skills/orkestra/scripts/ork.py`. Add an alias to `~/.bashrc` or `~/.zshrc` (or a small wrapper in `~/.local/bin/ork`):
> ```bash
> alias ork='python3 ~/.claude/skills/orkestra/scripts/ork.py'
> ```

### Configure (`/orkestra-setup`)

Run `/orkestra-setup` once after installing, and again whenever your models, harness, or loop settings change. It:

1. Detects the active harness (T3 Code, Claude Code, Codex, or other), available providers/models, landing access (GitHub / Gitea), and Linux `ork loop` readiness.
2. Asks once which model to route to each role (`lookup`, `scout`, `implement`, hard `implement`, `plan`, `review`, `design`, `write`), your conversation language, authorizations, optional parallel cap, optional `watchdog.wake`, and whether to configure `ork loop`.
3. Saves your profile in `ork.db` (`ork config-set`) without editing any skill files, keeping `git pull` clean.
4. Runs a smoke-test `lookup` worker to confirm dispatch works end to end.

Without a profile, orkestra routes by tier: **Haiku** for `lookup`, **Sonnet** for `scout`, standard `implement`, and `write`, and **Opus** for `plan`, `review`, `design`, and hard `implement` (exact defaults in [references/protocol.md](references/protocol.md)). Failed Sonnet implementation attempts escalate to Opus; tasks are never downgraded to save cost.

---

## Interactive orchestration

Open an agent session **in your project repository** (workers inherit your working directory and hooks) and run:

```text
/orkestra add rate limiting to the login endpoint
```

A typical run flows in four steps:
1. **Scout & frame:** a read-only scout maps the login handler and test setup; the orchestrator proposes a plan with decisions (`D1`, `D2`), file scopes, and `ACCEPT` commands, asking only what running commands cannot settle.
2. **Preflight & pilot:** `ork preflight` checks the newest base; the first task runs alone in its worktree, passes `ork verify`, and goes through an independent Opus review.
3. **Parallel waves:** once the pilot proves the brief template, remaining disjoint tasks run in parallel while your chat stays open for other questions or jobs.
4. **Land & close:** each approved task trial-merges and lands as a PR; `ork close` verifies the full suite on the base branch and cleans up worktrees.

Inspect state any time with `status` (backed by `ork status`):

```text
Running: rate-limit/T2.1 | [live]
Review: rate-limit/T1.1 | head 9c4e1a2b [verified]
Next: rate-limit T3 Add rate-limit headers and docs
Done: rate-limit | 1/3 tasks merged | landing pr
```

For an unattended queue:

```text
/orkestra night mode. Jobs: <your plans>
```

Before entering `full send` or `night`, orkestra runs a single kickoff preflight checking open forks, remote/service access, secrets, authorizations, and what to do when the queue runs dry.

### Modes

Switch modes at any time by naming the mode in any language. See [references/modes.md](references/modes.md).

| Mode | Best for | Decides alone | Stops for |
|---|---|---|---|
| `cowork` *(default)* | Interactive pairing | Reversible choices inside an agreed design | Design forks, scope changes, user-visible choices; previews each wave |
| `plan` | Designing before coding | Read-only scouting and planning only | Same as `cowork`; makes no repo edits or commits |
| `full send` | Moving fast while present | Also product/design forks (logged as `orkestra (full send)` decisions) | Unauthorized one-way doors |
| `night` | Unattended queue (optional deadline) | Same as `full send`, running ready plans in parallel | Never blocks; parks open questions and continues other work |

### Short commands

Recognized in every mode, standalone or inside a sentence, in any language (full list in [references/modes.md](references/modes.md)):

| Command | Action |
|---|---|
| `status` / `brief` | Prints the `ork status` card, or summarizes activity since the last brief |
| `continue` | Runs `ork reconcile` and `ork handoff`, then resumes from `ork.db` |
| `stop <job>` | Cancels running workers for `<job>` (or all jobs) and keeps their worktrees |
| `1a 2b` | Answers a numbered question batch |
| `show` / `close them` | Starts or stops local services to inspect the result |
| `close <job>` / `discard <job>` | Runs final proof + close, or previews and deletes after confirmation |
| `clean up` / `no parallel` | Previews & cleans safe worktrees (`ork cleanup`), or switches to sequential execution |

> [!IMPORTANT]
> **Default authorizations** (active unless disabled in `/orkestra-setup` or kickoff): commit, push, open PRs, merge PRs, uncapped parallel workers, and Opus. Orkestra **always asks** before deploys or remote changes, deletes outside the plan, `sudo`, and machine shutdown.

---

## Headless execution (`ork loop`)

`ork loop` executes planned tasks end to end without an interactive chat session. A `systemd --user` runner advances each task through a table-driven phase machine, launching every agent round in a **fresh session** so long retries never accumulate context rot:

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

*(Questions from `contract`/`green`, `cannot tell` from `acceptance`, or guard failures park the loop for human review.)*

### What `ork loop` provides

- **Sandboxed execution & FD-3 secret isolation:** step supervisors run in `orksteps.slice` with `env -i` outside `bwrap` (for `ork.db`, git, and forge access), while every agent round and untrusted step command (`setup`, `suite`, `hidden`, `mutation`, `proofs`) executes inside a `bwrap` scope under `ork.slice` with private tmpfs `$HOME`/`/tmp`/`/run` and `--unshare-net` on non-setup steps. Active units survive runner restarts and cannot read host credentials, sibling worktrees, or `ork.db`. The agent OAuth token is delivered over file descriptor 3—never appearing in `argv`, unit properties, or the journal—while `ORK_ROUND` blocks mutating `ork` calls and diff scanning catches leaked secrets.
- **Test-first TDD with hidden tests:** when JUnit output is configured (or TDD is forced on), the `red` round writes visible and hidden tests (plus optional property tests) before any code exists. `green` never sees hidden tests and cannot touch test files or protected configs, manifests, lockfiles, CI, or agent instruction files. Outputs are filtered before entering dossiers or later prompts (and rounds leaking hidden-test markers are invalidated), anti-tamper checks catch test-framework imports or frame introspection in production code, and optional mutation testing verifies test strength.
- **Admission control, spend caps, and backoff:** new units wait when host RAM, Linux memory pressure (PSI), or free disk drop below thresholds, and slice memory is capped automatically. Per-round, per-loop, and optional daily USD/token limits cap spend; provider rate limits (`waiting:provider`) and pending PR checks (`waiting:merge`) back off and retry automatically.
- **Dossiers, distilled memory, and follow-up claims:** each loop maintains a structured Markdown log (**dossier**) you can steer mid-run with `ork loop say`. Out-of-scope **issue claims** are verified by a read-only `claim_verify` round (private-repo issues can post automatically after the loop; public targets await `ork claim approve`), while **task claims** queue in `proposed` for `ork claim approve`. Finished loops distill lessons into `lessons.md` and `reviewer.md` (`ork memory`).
- **Four-level frozen configuration:** settings resolve across **Profile** (`ork config-set`) → **Job** (`ork plan-set --loop`) → **Task** (`ork task-set --loop`) → **Start** (`ork loop start|enqueue --set`) and freeze once a loop starts.

<details>
<summary>Common <code>ork loop</code> configuration keys and defaults</summary>

Inspect every key and its effective level for a task with `ork loop config <job> <n>`:

| Key | Default | Levels | Purpose |
|---|---|---|---|
| `loop.auth_token_file` | unset *(required)* | Profile | Mode-`600` OAuth token file under `~/.config/` |
| `loop.implementer.model` / `loop.reviewer.model` | `sonnet` / `opus` | P / J / T / S | Default models (`effort` defaults to `high`) |
| `loop.tdd` / `loop.suite_junit_cmd` | `auto` / unset | P / J / T / S · P / J | Enables `red` phase with visible + hidden tests (`loop.hidden_ratio=0.3`) |
| `loop.test_globs` / `loop.protected_globs` | repo test & config globs | P / J / T | Files `green` is forbidden from editing |
| `loop.canary_template` | `pytest` | P / J | Canary test verifying the runner detects failures (`unittest` for `unittest`-only repos) |
| `loop.max_rounds` / `loop.max_total_rounds` | `3` / `12` | P / J / T / S | Blocked rounds before `judge`/park, and total round cap |
| `budget.round_usd` / `budget.loop_usd` / `budget.daily_usd` | `$5` / `$20` / unset | P / J / T / S · P | Spend caps |
| `admission.min_mem_gb` / `admission.min_disk_gb` / `admission.max_psi` | `6` / `20` / `10` | Profile | Resource admission gates (`admission.slice_max=60%`) |
| `loop.provider_wait_max_h` / `loop.merge_wait_max_h` | `6` / `24` | P / J / T | Max automatic wait hours before parking |
| `memory.root` / `notify.cmd` | unset | Profile | Custom dossier/memory root and alert command |

</details>

### Setup

1. **Create and register the agent OAuth token.** Generate a token with `claude setup-token`, save it as a mode-`600` file under `~/.config/` (paths outside `~/.config/` are refused), and register it:

```bash
install -d -m 700 ~/.config/orkestra
# Save the token from `claude setup-token` into ~/.config/orkestra/claude.token
chmod 600 ~/.config/orkestra/claude.token
ork config-set loop.auth_token_file ~/.config/orkestra/claude.token
```

If `claude` is installed outside `~/.local/bin:/usr/local/bin:/usr/bin:/bin` (for example under nvm or npm), also set `loop.step_path`:

```bash
ork config-set loop.step_path "$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:/path/to/claude/dir"
```

2. **Enable lingering and validate the host and sandboxes:**

```bash
loginctl enable-linger "$USER"
ork loop runner --check
```

`--check` probes lingering, `bwrap`, nested user namespaces, token isolation, both step sandboxes (`proofs` without network, `setup` with network), and runs 8 real Claude Haiku probe rounds (one per role on a scratch repo; takes a couple of minutes and minimal tokens). If any probe fails—or if the `claude` binary changes later—the runner automatically triggers a fresh `--check` and holds new units until it passes.

3. **Install and enable the systemd user service:**

```bash
mkdir -p ~/.config/systemd/user
ork loop runner --units
# Prints BOTH ork-loop-runner.service and ork-notify@.service concatenated to stdout.
# Save each section into its respective file under ~/.config/systemd/user/, then:
systemctl --user daemon-reload
systemctl --user enable --now ork-loop-runner.service
```

*(Note: `notify.cmd` is baked into `ork-notify@.service` when `--units` runs; regenerate the unit if you change `notify.cmd` later.)*

### Running and managing loops

A job must be in `next` (with `--repo`, `--done-cond`, and `--suite`) and pass `ork preflight` before its first loop starts:

```bash
# 1. Create a planned job and task
ork plan-new "Add login rate limiting" --id rate-limit
ork plan-set rate-limit --repo /path/to/repo \
  --done-cond "Login endpoint returns 429 after 5 failed attempts" \
  --suite "pytest -q"
# Optional: enable JUnit-backed TDD (use loop.canary_template=unittest for unittest-only repos)
ork plan-set rate-limit --loop 'loop.suite_junit_cmd=pytest -q --junitxml={junit}'
ork plan-move rate-limit next
ork task-add rate-limit 1 --title "Add limiter middleware" --accept "pytest -q tests/test_rate_limit.py"
ork preflight rate-limit

# 2. Inspect effective settings and start (prints L<id>) or enqueue
ork loop config rate-limit 1
ork loop start rate-limit 1
# Or: ork loop enqueue rate-limit 1 --prio 10 --set budget.loop_usd=10

# Optional: run a single runner tick manually without the systemd daemon
ork loop runner --once
```

Check active and finished loops with `ork loops`:

```text
L1 rate-limit T1  review/running  rounds 4 (blocked 0)  sonnet/opus  12 min  $1.84  94210 tokens  last round-start 2026-12-05T17:14:02Z
unmanaged claude processes: 0
```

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

**Waiting vs. parked:** transient states (`waiting:admission`, `waiting:provider`, `waiting:merge`) retry automatically up to their configured limits. When human input is needed (a question, budget/round cap, repeated error, guard violation, or landing failure), the loop stops in `parked` with a `park_reason`. Inspect `ork loop show <L-id>` and the dossier, add guidance with `ork loop say`, and continue with `ork loop resume <L-id>`.

---

## Landing (PRs and merges)

`ork` supports three landing modes per job, auto-detected by `ork plan-set <job> --repo <path>` (override with `--landing pr|gitea|local`):

| Mode | Auto-detected when | How `ork land <attempt>` lands |
|---|---|---|
| `pr` | `origin` is `github.com` and `gh` is authenticated | Runs trial merge + `SETUP` + suite on newest base, pushes branch, opens PR, and checks CI once: refuses red checks (exit `1`), leaves the PR `pr_open` if checks are pending (settled by a later `ork reconcile` or `ork loop`'s `waiting:merge` retry), and merges with `--match-head-commit` once all checks pass (falling back to `--auto` only if GitHub queues it) |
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
| **Plans & programs** | `plan-new` `plan-set` `plan-move` `plans` `plan-show` `decide` `note` `note-close` `program-new` `program-show` `followups` |
| **Tasks & preflight** | `task-add` `task-set` `ready` `uses` `preflight` `brief-check` |
| **Attempts & gates** | `attempt-new` `attempt-set` `attempt-show` `dispatch` `verify` `review` |
| **Landing & cleanup** | `land` `pr` `reconcile` `clean` `close` `discard` `cleanup` `git-credential` |
| **Runs, profile & ops** | `run-start` `run-note` `run-show` `run-end` `config-set` `config-show` `status` `log` `handoff` `watchdog` |
| **Loop lifecycle** | `loops` `loop` (`start` `enqueue` `show` `config` `pause` `resume` `cancel` `drain` `say`) |
| **Loop runtime & review** | `loop` (`runner` `step` `event`) `claim` `memory` |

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
- `3` — refused by an enforced invariant (review cap, unsafe delete, unmerged tasks, live loop, invalid config level, etc.). Never work around an exit `3`.

---

## Repository layout

```text
orkestra/
├── SKILL.md                  orchestrator skill: workflow, ownership, gates
├── orkestra-setup/
│   └── SKILL.md              setup skill: harness, model routing, optional ork loop
├── references/
│   ├── protocol.md           plans, model routing, briefs, message formats (orkestra-v4)
│   ├── modes.md              cowork, plan, full send, night; preflight; short commands
│   ├── worker-rules.md       contract every interactive worker reads first
│   ├── harnesses.md          dispatching, tracking, and cancelling workers per harness
│   ├── loop-roles.md         role instructions for ork loop rounds (orkestra-loop-v1)
│   └── loop-schemas/         JSON schemas for loop round results and CLI JSON output
├── scripts/
│   ├── ork.py                core state, git, PR/Gitea landing, and CLI wiring (stdlib)
│   ├── orkloop/              ork loop package: runner, phase machine, bwrap, TDD, dossiers, claims
│   ├── overlap.sh            verifies parallel briefs declare disjoint files
│   ├── snap.sh               working-tree snapshot helper
│   └── version.py            automated PR versioning and changelog management
├── tests/                    stdlib test suite (test_ork, test_loop*, test_version) + fakes (tests/bin/)
├── install.sh                requirement checker and symlink installer
├── VERSION & CHANGELOG.md    semantic version and release notes
└── .github/                  CI (Python 3.10–3.14), PR version bumps, automatic releases
```

---

## Limitations

- **GitHub and Gitea PRs only.** Other git remotes land via local merge into the base branch.
- **Harness coverage.** Interactive orchestration is verified end to end on T3 Code; Claude Code, Codex, and other harnesses are documented in [references/harnesses.md](references/harnesses.md) but not yet verified end to end.
- **Headless runner scope.** `ork loop` is Linux-only (`systemd --user` + `bwrap`), currently invokes the `claude` CLI for rounds, and is in its first live release—validate hosts with `ork loop runner --check` before unattended runs.
- **Local state.** All orchestration state lives in one local SQLite database and does not sync across machines.

---

## Contributing & roadmap

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for development setup, test commands, design constraints, and the automated release process. Rules that must always hold belong in `scripts/ork.py` or `scripts/orkloop/` with tests—never only in prose.

Upcoming improvements and next-version `ork loop` work are tracked under the [`v2`](https://github.com/erentaskiran/orkestra/issues?q=is%3Aissue+is%3Aopen+label%3Av2) issue label.

## License

[MIT](LICENSE)
