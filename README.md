<div align="center">

# orkestra

**An orchestrator skill for coding agents. You work with one agent; it runs parallel workers in isolated git worktrees, enforces checks and review gates in code, and lands changes as pull requests.**

[![tests](https://github.com/erentaskiran/orkestra/actions/workflows/test.yml/badge.svg)](https://github.com/erentaskiran/orkestra/actions/workflows/test.yml)
[![release](https://img.shields.io/github/v/release/erentaskiran/orkestra)](https://github.com/erentaskiran/orkestra/releases)
[![license: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue)
![dependencies: none](https://img.shields.io/badge/dependencies-none-brightgreen)

</div>

---

## Why

A single coding agent spends your conversation on mechanics: reading files, running tests, and juggling branches. Running several agents at once creates a different problem: they lose track of decisions, edit the same files, and merge unreviewed work.

orkestra separates judgment from mechanics:

- **The orchestrator** (the agent you talk to) owns the plan and the outcome. It frames the work with you, writes scoped briefs, evaluates worker reports and review findings, and keeps your conversation free while workers run in the background.
- **`ork`** (a single-file Python CLI with no external dependencies) owns the state and enforces the rules. Plans, numbered decisions, tasks, worktrees, verification, review round limits, merges, and cleanup live in one local SQLite database. Rules live in code so an agent cannot forget or bypass them.

It is built for developers who use a coding agent with skill loading and background sub-agents, and want parallel execution backed by deterministic git, test, and review checks.

## How a job works

```mermaid
flowchart LR
    Plan["Plan<br/>with orchestrator"] --> Ready["ork ready<br/>unblocked tasks"]
    Ready --> Work["ork attempt-new<br/>worker commits"]
    Work --> Verify["ork verify<br/>scope & tests"]
    Verify --> Review["Opus review<br/>max 2 rounds"]
    Review -- "fix (round 1)" --> Work
    Review -- "pass" --> Land["ork land<br/>trial merge & PR"]
    Land --> Clean["ork clean"]
    Clean -- "next wave" --> Ready
    Clean -- "all merged" --> Close["ork close<br/>proof on base"]
```

Each task runs in its own branch (`ork/<job>/T<n>.<attempt>`) and git worktree. Independent tasks run in parallel with no fixed cap. Before dispatching a wave in the same repository, `overlap.sh` checks that no two briefs claim the same file; tasks that touch shared files are ordered with `--after`. The first task of a job runs alone as a pilot so brief defects surface before fanning out.

## Requirements

| Requirement | Details |
|---|---|
| OS | Linux or macOS (`ork.py` uses `fcntl`; `install.sh` uses `bash` and symlinks) |
| Python | 3.10 or newer, standard library only (`sqlite3` included) |
| git | 2.17 or newer (`git worktree remove`) |
| [`gh`](https://cli.github.com/) | Optional. Used for `github.com` PRs when authenticated; without it, `ork` merges locally. Gitea PRs use Python's standard library and need no extra tool |
| Agent harness | Must load skills and start background agents with a chosen model. Tested end to end on T3 Code; Claude Code and others are documented in [harnesses.md](references/harnesses.md) |
| Models | Defaults to Claude Haiku, Sonnet, and Opus 5.5; run `/orkestra-setup` to route roles to other models and providers without editing skill files |

## Install

### Let your agent do it

Paste this prompt into Claude Code or another coding agent with shell access:

```text
Install the orkestra skill from https://github.com/erentaskiran/orkestra:
1. Clone it to ~/.local/share/orkestra-src (or run git pull if it is already cloned there).
2. Run ./install.sh --check and show me the output. If a required item is missing, stop and tell me how to install it on this OS.
3. Run ./install.sh (add --all if I also use Codex or ~/.agents/skills).
4. Run python3 -I tests/test_ork.py and show me the summary line.
5. Run python3 ~/.claude/skills/orkestra/scripts/ork.py --help to confirm the link works.
6. If gh is not logged in, tell me that orkestra will merge locally until I run gh auth login.
7. Read ~/.local/share/orkestra-src/orkestra-setup/SKILL.md and follow it to pick my models and provider for each role.
Then tell me in three lines how to start: open my project, run /orkestra, and describe the job.
```

### Manual install

```bash
git clone https://github.com/erentaskiran/orkestra ~/.local/share/orkestra-src
cd ~/.local/share/orkestra-src
./install.sh --check
./install.sh
python3 -I tests/test_ork.py
```

Then start a new agent session (so it loads the new skills) and run `/orkestra-setup` once (see [Configure](#configure)).

`install.sh` creates symlinks at `~/.claude/skills/orkestra` and `~/.claude/skills/orkestra-setup` rather than copying files, so `git pull` updates the installed skill in place. An existing real directory named `orkestra` is never overwritten.

- `./install.sh --all` also links into `~/.agents/skills` and `~/.codex/skills` when those directories exist.
- `./install.sh --dir <path>` links into any other skill directory (repeatable).
- `./install.sh --uninstall` removes the symlinks created by `install.sh` (pass `--all` or `--dir <path>` if you installed with those flags).

## Configure

Run `/orkestra-setup` once after installing, and again when your models or your harness change. It:

1. detects the harness it runs in (T3 Code, Claude Code, Codex or other) and lists the providers and models it can use;
2. asks you, in one message, which model to use for each role (lookup, scout, implement, hard implement, plan, review, design, write), the language to talk in, which default authorizations should ask first, and an optional cap on parallel workers;
3. saves the answers as your profile in the ork database (`ork config-set`), without editing any skill file, so `git pull` still updates the skill;
4. starts one small worker with your lookup model to prove the setup works.

At the start of every session orkestra reads the profile (`ork config-show`); its values replace the defaults in `protocol.md` and `harnesses.md`. Without a profile, the Claude defaults apply (Haiku, Sonnet and Opus by role; protocol.md section 2).

## Quick start

Open your agent session **in your project repository** (workers start in the session's working directory and inherit its hooks) and run:

```text
/orkestra add rate limiting to the login endpoint
```

The orchestrator scouts the repository, proposes a plan with tasks, decisions, and a done condition, and asks only what running a command cannot settle. Once agreed, it dispatches workers in the background while keeping the conversation open.

For an unattended run:

```text
/orkestra night mode. Jobs: <your plans>
```

Before starting, orkestra runs a single preflight: it checks missing decisions, service access, secrets, authorizations, and what to do when the queue runs dry. It then runs ready plans in parallel until the queue is done (or until a time you name) and stores a morning brief.

## What orkestra enforces

- **Plans and history in one database.** Goal, cause, change summary, numbered decisions (with replacement history), ruled-out approaches, open questions, tasks, attempts, reviews, and an event log live in SQLite. `ork plan-show <job>` prints any plan as Markdown.
- **Role-based model routing.** Haiku for lookups, Sonnet for scouting and standard implementation, Opus for planning, review, UI design, and hard implementation (auth, persistence, concurrency, public interfaces, cross-module changes). Failed Sonnet attempts escalate to Opus; tasks are never downgraded.
- **Structured worker protocol (`orkestra-v4`).** Every brief carries only the relevant decisions, ruled-out paths, sourced context, and known pitfalls. Every worker report must follow a fixed schema, cite sources for every claim, and surface open questions and assumptions.
- **Dispatches come from ork.** `ork dispatch` prints the exact text a worker starts with, from the brief stored in the database (kept under `~/.local/share/orkestra/briefs`, so a reboot loses nothing), and records it. `ork brief-check` must pass first: required fields, `EDIT` paths that exist on the newest base, decisions the task uses, and an `ACCEPT` that fails on the base.
- **Preflight before work.** `ork preflight <job>` fetches origin, warns when the plan was written against a base that has since moved (and which commits touch the tasks' paths), checks git identity and landing access, and runs `SETUP` and the suite on the newest base. A job's first attempt needs it.
- **Programs.** Decisions and notes that bind several jobs live once in a program (`P1`, `P2`, ...), and `--after-jobs` orders jobs, so a multi-job run needs no copying and no manual sequencing.
- **Verification in code.** `ork verify` rejects uncommitted work, commits outside the brief's `EDIT`/`CREATE` paths, stray writes to your parent checkout, and failing acceptance or suite commands.
- **Bounded review gate.** Every implementation task gets an independent Opus review. Only findings with concrete proof block; non-blocking items become follow-up notes. `ork review` allows at most two rounds so review and fix cannot loop indefinitely, accepts a verdict only after a review worker was dispatched for that commit, and is the only way to approve: a commit after an approval needs a new review, and skipping one takes `--dangerously-skip-review --reason`, which shows up in the status and the closing card.
- **The orchestrator stays an orchestrator.** It edits code only in a collapsed attempt (`attempt-new --collapse`, at most `limit.collapse_lines` changed lines) or as the one fix after a review block (at most `limit.fix_lines`); `ork land` refuses an attempt no worker was dispatched for.
- **Follow-ups do not pile up.** `ork close` refuses while a follow-up is open; `ork followups <job> --promote <draft>` moves them into a draft plan.
- **Safe landing.** `ork land` runs a trial merge against the newest base with `SETUP` and the full test suite in a throwaway worktree first. For GitHub PRs (`pr`), it merges with `--match-head-commit` and falls back to auto-merge when required checks are pending. For Gitea PRs (`gitea`), `ork` checks commit statuses and reviews itself and merges only the verified commit without auto-merge. See [Landing](#landing).
- **Safe cleanup.** `ork` removes only worktrees and branches it created, only after merge or confirmed discard, and never when uncommitted files or unrecorded commits exist. Discarded commit hashes are logged before removal.
- **Crash recovery.** `ork reconcile` settles PRs that merged or closed while the session was away, resolves attempts interrupted mid-creation, and finishes pending cleanup. `ork handoff` prints the whole state (run, the user's recorded instructions, jobs, ready tasks) for a compacted or new session, and `ork watchdog`, run from a systemd user timer, notices a run that stalled or passed its end time and runs a wake command.

## Modes and commands

Switch modes at any time by naming the mode.

| Mode | When to use it | What orkestra decides alone | When it stops |
|---|---|---|---|
| `cowork` (default) | Working interactively | Reversible choices inside an agreed design | Design forks, scope changes, user-visible choices; previews each wave |
| `plan` | Designing before coding | Read-only scouting and planning only | Same as `cowork`; makes no repo edits or commits |
| `full send` | Moving fast while present | Also product and design forks (logged as `orkestra (full send)` decisions) | Unauthorized one-way doors |
| `night` | Unattended run until the queue is done (or an optional deadline) | Same as `full send`, across all ready plans in parallel | Never blocks; parks open questions and continues other work |

Short commands work in every mode, alone or inside a sentence, in any language (orkestra matches the meaning, not the exact words).

| Command | Action |
|---|---|
| `status` | Prints the status card from `ork status` (decided for you, waiting on you, kept for you, running, review, landing, next, done) |
| `brief` | Summarizes activity since the last brief or run start |
| `continue` | Runs `ork reconcile` and `ork status`, then resumes from the database |
| `stop <job>` | Cancels running workers for `<job>` (or all jobs) and keeps their worktrees |
| `1a 2b` | Answers a numbered question batch |
| `show` / `close them` | Starts or stops local services needed to test the result |
| `close <job>` | Runs `ork close <job>` (final proof on base, cleanup, close) |
| `discard <job>` | Previews what will be removed and deletes only after confirmation |
| `clean up` | Lists removable, kept, and non-orkestra worktrees (`ork cleanup --dry-run`), then cleans on confirmation |
| `no parallel` | Runs tasks sequentially until you re-enable parallel execution |
| `cowork` / `plan` / `full send` / `night` | Switches mode (`full send` and `night` run preflight first) |

**Default authorizations** (active in every mode unless you turn them off): commit, push, open PRs, merge PRs, parallel workers with no cap, and Opus. Orkestra always asks before deploys or remote changes, deletes outside the plan, `sudo`, and machine shutdown.

## Landing

`ork` supports three landing modes per job:

- `pr` — GitHub pull requests via `gh`.
- `gitea` — Gitea pull requests via the Gitea REST API using Python's standard library.
- `local` — direct `git merge --no-ff` into the local base branch.

When you run `ork plan-set <job> --repo <path>`, `ork` detects the landing mode automatically (unless you pass `--landing pr|gitea|local`):

- If `origin` is `github.com` and `gh` is authenticated, it selects `pr` (otherwise `local`).
- For any other host, it requests `<host>/api/v1/version` (using `GITEA_URL` when its host matches `origin`). If the host answers as Gitea, it selects `gitea`; otherwise it selects `local`.

### Gitea setup

Store Gitea credentials in `~/.config/orkestra/gitea.env` (override the path with `ORK_GITEA_ENV`). The file must be mode `0600` and owned by your user; otherwise `ork` refuses to read it (exit `3`).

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

`ork` never logs `GITEA_TOKEN`, never passes it in command arguments, and never writes it to git config. API requests send it only when `GITEA_URL` matches `origin`'s host.

When `ork plan-set` configures `gitea` landing, it installs `ork.py git-credential` as the credential helper for `GITEA_URL` in that repository's local git config only. That lets `git fetch` and `git push` run over HTTPS without prompts.

### Gitea merge gates

`ork` enforces Gitea merge gates itself on the verified head commit and never uses Gitea auto-merge (and rejects `--squash`):

- **Commit statuses:** at least one non-ignored status must be posted on the verified head, and every status on that head must be `success`, except contexts listed in `GITEA_IGNORE_CHECKS`.
- **Reviews:** every user listed in `GITEA_REVIEWERS` must have a review on that verified head (reviews on older commits do not count).

Both `GITEA_IGNORE_CHECKS` and `GITEA_REVIEWERS` are optional comma-separated keys in `gitea.env` and are empty by default.

- `ork land <attempt>` pushes the branch, opens the PR, and merges it only at the verified head when all gates hold. Otherwise it leaves the PR open and exits `1`, naming what it is waiting for. Re-running `ork land <attempt>` once the gates hold re-runs the trial merge on the newest base and merges without opening a second PR.
- `ork pr <attempt>` prints commit statuses and reviews for the verified head. Add `--wait` to poll every `ORK_POLL_SECONDS` (default `30` s, `--timeout` default `3600` s) until nothing is pending and all required reviews are posted. It only reads and never merges.
- `ork reconcile` records Gitea PRs that merged or closed externally; it never merges a Gitea PR.

## The `ork` CLI

The orchestrator calls `ork.py`, and you can call it directly to inspect or manage state. Run `python3 scripts/ork.py --help` or `python3 scripts/ork.py <command> --help` for full usage.

| Area | Commands |
|---|---|
| Plans | `plan-new` `plan-set` `plan-move` `plans` `plan-show` `decide` `note` `note-close` `program-new` `program-show` `followups` |
| Tasks | `task-add` `task-set` `ready` `uses` `preflight` `brief-check` |
| Attempts and checks | `attempt-new` `attempt-set` `attempt-show` `dispatch` `verify` `review` |
| Landing and cleanup | `land` `pr` `reconcile` `clean` `close` `discard` `cleanup` `git-credential` |
| Runs, config, and inspection | `run-start` `run-note` `run-show` `run-end` `config-set` `config-show` `status` `log` `handoff` `watchdog` |

**Paths and environment variables**

| Setting | Default | Override |
|---|---|---|
| State database | `~/.local/state/orkestra/ork.db` | `ORK_STATE` (directory) |
| Worktrees | `~/.local/share/orkestra/worktrees/<repo>/<job>/T<n>.<attempt>` | `ORK_WORKTREES` (root directory) |
| Briefs | `~/.local/share/orkestra/briefs/<job>/T<n>.md` | `ORK_BRIEFS` (root directory) |
| GitHub CLI binary | `gh` | `ORK_GH` |
| Gitea credentials file | `~/.config/orkestra/gitea.env` | `ORK_GITEA_ENV` (file path) |
| Gitea PR poll interval | `30` seconds (`ork pr --wait`) | `ORK_POLL_SECONDS` |

**Exit codes**

- `0` — command succeeded.
- `1` — a check failed (output explains the failure).
- `2` — invalid arguments or missing job, task, note, or attempt.
- `3` — refused by an enforced rule (review round limit, unsafe delete, unmerged tasks, etc.). Do not work around a refusal.

## Repository layout

```text
orkestra/
├── SKILL.md              the orchestrator skill: workflow, ownership, review gate
├── references/           read by the orchestrator and its workers
│   ├── protocol.md       plans, model routing, brief templates, message formats
│   ├── modes.md          cowork, plan, full send, night; preflight; short commands
│   ├── worker-rules.md   the contract every worker reads first (orkestra-v4)
│   └── harnesses.md      starting, tracking and cancelling workers per harness
├── scripts/
│   ├── ork.py            single-file state and git CLI (Python standard library)
│   ├── snap.sh           working-tree snapshot helper
│   └── overlap.sh        checks that parallel briefs touch disjoint files
├── orkestra-setup/       setup skill: models and providers per role
├── install.sh            requirement check and symlink installer
├── tests/                ork tests with scratch repos, a fake gh and a fake Gitea
└── .github/              CI, version bump per PR, release per merge, issue and PR templates
```

## Limitations

- **GitHub and Gitea PRs only.** Pull request landing supports `github.com` (via `gh`) and Gitea (via its REST API). Other remotes land via local merge into the base branch.
- **Tested end to end on T3 Code only.** Claude Code and other harnesses are documented in [harnesses.md](references/harnesses.md) but have not been verified end to end.
- **Local state.** All plans, attempts, and logs live in a single local SQLite file and do not sync between machines.
- **Claude-oriented model routing.** The default routing table targets Claude Haiku, Sonnet, and Opus 5.5; run `/orkestra-setup` to route roles to other models and providers.
- **Unix only.** `ork.py` uses `fcntl` for locking and `install.sh` uses `bash` and symlinks.

## Contributing

Issues and pull requests are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines and test commands. Rules that must hold belong in `ork.py` with a test, not only in prose.

## License

[MIT](LICENSE)
