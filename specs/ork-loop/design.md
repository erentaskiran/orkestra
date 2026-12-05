# ork loop: design

Implements `requirements.md` (revision 5). Constraint from CONTRIBUTING.md: `ork.py` stays one file,
standard library only, Python ≥ 3.10. External programs: `git`, `gh`, `systemd-run`, `systemctl`,
`loginctl`, `env`, `bwrap` (bubblewrap ≥ 0.8), `timeout` (coreutils), the agent CLI.

Facts about Claude Code 2.1.335 used below, checked against `claude --help`, the binary and live `-p` calls
(2026-12-05): `--json-schema`
takes inline JSON; `--settings` takes a file; `--setting-sources` accepts `user,project,local` (with
`CLAUDE_CONFIG_DIR` set, `user` means that directory); `--strict-mcp-config`; permission modes include
`acceptEdits` and `dontAsk` (calls not pre-approved are denied), but with `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB`
set the CLI forces the `default` mode whatever `--permission-mode` says (stderr: "Permission mode forced to
default"), `autoAllowBashIfSandboxed` approves nothing, and under `-p` a call without an allow rule is denied;
the scrub keeps `CLAUDE_CODE_OAUTH_TOKEN` out of Bash, and it creates empty stubs in the starting directory
(`package.json`, lock files, `.npmrc`, `.yarnrc*`, `bunfig.toml`, `.gitmodules`, `.env*`, the dirs
`.claude/commands`, `.claude/agents`, `node_modules/.bin`; the Write tool adds `.claude/.cc-writes`); env vars
`CLAUDE_CONFIG_DIR`,
`CLAUDE_CODE_OAUTH_TOKEN`, `CLAUDE_CODE_DISABLE_AUTO_MEMORY`, `CLAUDE_CODE_DISABLE_CLAUDE_MDS`,
`CLAUDE_CODE_TMPDIR`, `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB`; settings `sandbox.{enabled, failIfUnavailable,
allowUnsandboxedCommands, autoAllowBashIfSandboxed}`, `sandbox.filesystem.{denyRead, allowRead, allowWrite,
denyWrite}` (allowRead overrides denyRead), `sandbox.network.{allowedDomains, allowUnixSockets,
allowAllUnixSockets}`; permission rules use `//` for absolute paths; `-p` silently ignores an invalid
settings file. systemd 259: `RuntimeMaxSec=` on scopes; nested scopes from a scope; `set-property` on a
slice without a unit file; a dash in a slice name means hierarchy; a successfully finished scope is removed
at once (so its `MemoryPeak` is gone), a timed-out one stays `failed` until `reset-failed`; a scope inherits
the caller's environment. bwrap 0.12 fails on a missing `--ro-bind` source (ork uses `--ro-bind-try`).
`/etc/resolv.conf` on this machine points into `/run/systemd/resolve`. cgroup v2 `memory.peak` is readable by
the user. Anything not checkable statically is probed by `ork loop runner --check` (§7.5).

`ORK` is `<python> <abs path of ork.py>`, rendered with `shlex.quote` wherever ork writes a command (there is
no `ork` executable). Paths: `STATE` ork's state dir; `HIDDEN = ~/.local/share/orkestra-hidden`;
`SESS = ~/.local/share/orkestra-sessions`; `CACHE = ~/.cache/orkestra/agent/L<id>/u<seq>` (one per round,
deleted when the round ends);
`PKG = STATE/pkgcache/<repo>`; `WORKTREES` ork's worktree root.

## 1. Components

```
user / orchestrator ──ORK loop enqueue|start|say|claim approve|memory accept──▶ ork.db (WAL)
                                                                                ▲
ork loop runner (user service, Type=notify, WatchdogSec=300, Restart=on-failure,│
                 OnFailure=ork-notify@, default user slice)  ────────────────────┘
   │ tick every loop.tick_s: reconcile · admission · budget · parallel · timeouts · start units
   │ round ─▶ systemd-run --user --scope --slice=ork.slice ─▶ env -i wrapper ─▶ bwrap (round sandbox)
   │            ─▶ claude (its own Bash sandbox nested inside)
   │ step  ─▶ systemd-run --user --scope --slice=orksteps.slice ─▶ env -i wrapper ─▶ ORK loop step L <kind>
   │            each command it runs ─▶ systemd-run --user --scope --slice=ork.slice ─▶ bwrap (step sandbox)
   │ collect units whose rc exists · classify · advance phase
```
The tick does DB work, file reads and short timed calls (`systemctl show`, `systemctl set-property`,
`systemctl reset-failed`, `systemd-run` launches, each with a 10 s timeout). Everything else runs in steps:
git, rendering and syncing the dossier, forge calls, `notify.cmd`. The tick never waits on `locked(repo)`;
an exception while handling one loop parks that loop with the error and the tick continues. Agents never
commit and never call ork with authority (S2).

## 2. Data model (additions to ork.db)

```sql
CREATE TABLE loops(id INTEGER PRIMARY KEY, job TEXT, n INTEGER, attempt TEXT, phase TEXT, state TEXT,
  seq INTEGER, blocked_rounds INTEGER, total_rounds INTEGER, usd REAL, tokens INTEGER, depth INTEGER,
  config TEXT, red_head TEXT, verified_head TEXT, open_blockers TEXT, judged_at_max INTEGER DEFAULT 0,
  created TEXT, updated TEXT, park_reason TEXT, wait_since TEXT, wait_kind TEXT, backoff_s INTEGER,
  merge_probe TEXT);
  -- state: queued | running | waiting:admission | waiting:budget | waiting:provider | waiting:merge
  --        | parked | paused | cancelled | done
CREATE TABLE loop_units(id INTEGER PRIMARY KEY, loop INTEGER, seq INTEGER, kind TEXT, role TEXT,
  phase TEXT, model TEXT, session TEXT, unit TEXT, dir TEXT, token TEXT, started TEXT, ended TEXT,
  outcome TEXT, usd REAL, tokens INTEGER, peak_bytes INTEGER, compacted INTEGER DEFAULT 0, retry_of INTEGER,
  error TEXT);
  -- kind: round | step; outcome: ok | invalid | failed | lost | timeout | policy | provider-limit
  --        | budget-hit | no-sandbox | tampered
CREATE TABLE loop_commits(loop INTEGER, unit INTEGER, sha TEXT PRIMARY KEY, role TEXT);
CREATE TABLE dossier(id INTEGER PRIMARY KEY, loop INTEGER, section TEXT, author TEXT, text TEXT,
  replaces INTEGER, unit INTEGER, external INTEGER DEFAULT 0, ts TEXT);
CREATE TABLE claims(id INTEGER PRIMARY KEY, loop INTEGER, kind TEXT, target TEXT, title TEXT, body TEXT,
  evidence TEXT, state TEXT, verdict TEXT, ref TEXT, task_n INTEGER, ts TEXT);
  -- proposed | verifying | confirmed | held | confirmed-pending | rejected | duplicate | filed
  -- | over-budget | refused | approved
CREATE TABLE memory_entries(id INTEGER PRIMARY KEY, project TEXT, file TEXT, loop INTEGER, text TEXT,
  state TEXT, ts TEXT);   -- file: lessons | reviewer; state: proposed | accepted | rejected | archived
CREATE TABLE hidden(loop INTEGER, path TEXT, sha TEXT, test_ids TEXT, PRIMARY KEY(loop, path));
CREATE TABLE baseline(loop INTEGER PRIMARY KEY, base TEXT, test_ids TEXT, failing TEXT, count INTEGER);
CREATE TABLE loop_queue(job TEXT, n INTEGER, prio INTEGER, ts TEXT, PRIMARY KEY(job, n));
CREATE TABLE renders(path TEXT PRIMARY KEY, hash TEXT, ts TEXT);
CREATE TABLE outbox(id INTEGER PRIMARY KEY, kind TEXT, loop INTEGER, payload TEXT, state TEXT,
  attempts INTEGER DEFAULT 0, next_at TEXT, ts TEXT);
  -- kind: render | sync | notify | forge; state: pending | done | failed; drained by `post` steps;
  -- a failure sets next_at = now + 1, 2, 4, 8 min; after 5 attempts state failed + one outbox-failed notice
CREATE TABLE spend(day TEXT PRIMARY KEY, usd REAL, tokens INTEGER);
```
`jobs` and `tasks` gain `loop_config` TEXT (JSON). Task states gain `proposed`; `ready_tasks` and dispatch
skip it. `db()` adds `journal_mode=WAL` and keeps `timeout=60`; every runner write goes through `locked()`.

## 3. Phase machine

```
start ─▶ contract ─▶ red ─▶ green ─┬─▶ verify ─▶ review ─▶ [proofs] ─▶ acceptance ─▶ land ─▶ distill ─▶ done
 (tdd off: contract ─▶ green)      │      │fail      │block               │not met   (acceptance off:
                                   │      └──────────┴────────────────────┴──▶ B          review ─▶ land)
                                   └─ green result with disputes ─▶ judge
B: blocked_rounds += 1; then
     blocked_rounds < max_rounds                                           ─▶ green
     blocked_rounds ≥ max_rounds and open blockers and not judged_at_max   ─▶ judge
     otherwise                                                             ─▶ parked
judge (any): no open blocker ─▶ verify; blockers remain and blocked_rounds < max_rounds ─▶ green;
             blockers remain and blocked_rounds ≥ max_rounds ─▶ parked
judge run while blocked_rounds ≥ max_rounds sets judged_at_max := 1
review pass: open_blockers := []
land: merged ─▶ distill | PR open / CI pending ─▶ waiting:merge | conflict, red suite, failed CI,
      merge_wait_max_h, 5 identical unclassified refusals ─▶ parked
acceptance cannot tell ─▶ parked
contract or green status question ─▶ parked (reason question); green status blocked ─▶ B
parked ─(ork loop resume [--phase p] [--add-rounds n])─▶ the phase it parked in, or p (a phase already reached)
anywhere: total_rounds ≥ max_total_rounds | usd ≥ budget.loop_usd | invalid twice | lost twice
          | timeout twice | budget-hit twice | failed twice | policy | no-sandbox | git-tamper | secret-in-diff
          | readonly-violation | provider wait > provider_wait_max_h ─▶ parked
```
Steps inside phases: `start` (attempt-new + baseline), `setup` (SETUP in the loop worktree, with
`UV_LINK_MODE=copy`, before red and after red's cleanup when `deps` changed), `commit` (after red and green:
secret scan, commit, record sha; after red also cleanup and marker scan), `redcheck` (end of red), `verify`,
`collect` (after every read-only round: R7 `git status`, S4 git hashes, R3 quote checks), `proofs` (R3
command re-runs after a review; contract commands before acceptance), `land`, `post` (drains `outbox`).
`ork loop` refuses any transition not drawn (exit 3). Escalation: green uses `escalate_model` once
`blocked_rounds ≥ escalate_after`.

## 4. Units: invocation and the completion contract

Unit directory `D = STATE/loops/L<id>/u<seq>/`: `prompt.txt` (steps: empty), `out.json`, `err.log`, `rc`,
`peak`. Round config dir `C = SESS/L<id>/u<seq>/` (`CLAUDE_CONFIG_DIR`; holds `settings.json`, written by
ork, and the session transcript; kept until the dossier is archived). Wrapper, launched by
`systemd-run --user --scope --slice={slice} --unit=ork-L{id}-u{seq} -p RuntimeMaxSec={t+60}` with argv:
```
env -i {ENV…} sh -c 'ulimit -c 0; D="$1"; W="$2"; TO="$3"; T="$4"; shift 4; cd "$W" &&
    "$TO" --kill-after=30s "$T" "$@" <"$D/prompt.txt" >"$D/out.json" 2>"$D/err.log"; r=$?;
    cat "/sys/fs/cgroup$(cut -d: -f3 /proc/self/cgroup)/memory.peak" >"$D/peak" 2>/dev/null;
    echo $r >"$D/rc"' sh {D} {cwd} {timeout_bin} {timeout_s} {argv…}
```
`{timeout_bin}` is an absolute path (`loop.timeout_bin`, default `/usr/bin/timeout`; tests point it at
`fake_timeout.py`). Finished: `D/rc` exists (124/137 → `timeout`). After `loop.launch_grace_s`, no `rc` and
the scope not active: `timeout` if `systemctl --user show -p Result` says `timeout` (then `reset-failed`),
else `lost`. `peak` feeds admission (§7.4).

Round environment `{ENV}` (nothing else): `HOME`, `PATH` (`loop.step_path`), `LANG`,
`CLAUDE_CONFIG_DIR=C`, `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`, `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`,
`CLAUDE_CODE_DISABLE_CLAUDE_MDS=1`, `CLAUDE_CODE_TMPDIR` (red: `HIDDEN/L<id>/.tmp/cli`; others:
`CACHE/cli`), `ORK_ROUND`, `ORK_ROUND_STATE=STATE`, `ORK_STATE=STATE`, `TMPDIR`, `PIP_CACHE_DIR`,
`UV_CACHE_DIR`, `npm_config_cache` (red: under `HIDDEN/L<id>/.tmp`; others: under `CACHE`).
The agent token is not in `{ENV}` and never in an argv, a unit property or the journal: below `timeout(1)`
`sh` opens `loop.auth_token_file` on fd 3 outside the sandbox, and inside it `sh` reads fd 3 into
`CLAUDE_CODE_OAUTH_TOKEN`, closes fd 3 and execs the CLI (`units.py` `ROUND_TOKEN_FD`, `ROUND_TOKEN_EXEC`).
Step supervisor environment: the round list minus the `CLAUDE_*` and `ORK_ROUND*` entries, with `TMPDIR` and
caches moved under `STATE/tmp/L<id>`, plus
`XDG_RUNTIME_DIR`, `DBUS_SESSION_BUS_ADDRESS` (for nested `systemd-run`), and every `ORK_*` override the
runner itself has (test doubles).

The round's command is the agent CLI inside the round sandbox (§7.6):
`bwrap {round sandbox args} -- {claude argv}`. Round argv (`loop.<role>.cmd` template, filled by ork,
passed as argv):
```
claude -p --model {model} --effort {effort} --session-id {session} --output-format json
  --json-schema {schema_json} --settings {C}/settings.json --setting-sources user --strict-mcp-config
  --disallowedTools WebFetch,WebSearch --permission-mode {acceptEdits | dontAsk} --max-budget-usd {round_usd}
  [--add-dir {HIDDEN}/L{id}]      # red only
```
`acceptEdits` for red and green, `dontAsk` for read-only roles. With `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`
2.1.335 runs every round in the `default` mode instead, so the mode flag only states the intent and the allow
rules of §7.1 grant what a round may do (sandboxed Bash in every role, edits for red and green).
`--setting-sources user` with
`CLAUDE_CONFIG_DIR=C` means only ork's generated settings apply; nothing is read from the worktree or the
user's real config. ork still refuses to start a round when the worktree contains `.claude/`,
`CLAUDE.local.md` or `.mcp.json` files or symlinks not in the base commit (an empty dir is none). The CLI's
empty stubs (see the facts at the top) land in the worktree of a write round; when ork collects a red or green round it
removes each stub file that is empty and untracked and each stub dir that is empty, so no step commits them;
`runner --check` does the same before it looks for agent files.

Step argv: `ORK loop step L<id> <kind> --unit {seq}`. Each command a step runs (SETUP, suite, hidden run,
mutation, proof commands, trial-merge suite) is its own scope in `ork.slice` around the step sandbox (§7.3),
with `-p BindsTo=` the step's scope so it dies with the step; cancel, timeout and lost stop matching scopes.
Launches use a detached `Popen(start_new_session=True)` that the runner reaps (systemd-run `--scope` only
returns when its command exits). Unit timestamps use seconds (`ORK_CLOCK`), not ork's minute-resolution
`now()`.
Steps are idempotent: `verify` uses a fresh trial worktree; `land` branches on the attempt state (§14).

Classification of `out.json` before schema validation (§7.5 records the real field names):

| Condition | Outcome |
|---|---|
| `subtype == "success"`, `structured_output` present, and `permission_denials` names a file tool (Read, Edit, Write, MultiEdit, NotebookEdit, Glob, Grep) | `failed`, the denied tool and paths in the reason and dossier Rounds (#89, D9, D19) |
| `subtype == "success"` and `structured_output` present | validate (L4); each other denial (Bash deny rules) is a `permission-denied` event, never a failure (D19) |
| `subtype == "error_max_budget_usd"` | `budget-hit` (retry once, B1) |
| `api_error_status` 429/529 or `terminal_reason` naming a usage/rate limit | `provider-limit` |
| `safety_stops` non-empty, `stop_reason == "refusal"`, or a policy error in `terminal_reason` | `policy` |
| `err.log` or result reporting that the sandbox could not start | `no-sandbox` |
| any other `is_error` or non-JSON output | `failed` (retried once) |

## 5. Round inputs and results

### 5.1 Prompt sections per role

Prompt = `RULES: orkestra-loop-v1 · ROLE · LOOP · UNIT`, role instructions from
`references/loop-roles.md#<role>`, then only these sections, in this order:

| Section | contract | red | green | review | acceptance | judge | claim-verify | distill |
|---|---|---|---|---|---|---|---|---|
| USER NOTES (`ork loop say`, non-external) | ✓ | ✓ | ✓ | ✓ | ✓ | | | |
| REQUEST (verbatim) | ✓ | ✓ | ✓ | ✓ | ✓ | | | ✓ |
| BRIEF | ✓ | ✓ | ✓ | ✓ | | | | |
| CONTRACT | | ✓ | ✓ | ✓ | ✓ | ✓ | | ✓ |
| DOSSIER: Decisions, Ruled out, Open questions | ✓ | ✓ | ✓ | ✓ | | | | ✓ |
| DOSSIER: Rounds (M5) | | | ✓ | ✓ | | | | ✓ |
| lessons.md (accepted) | ✓ | ✓ | ✓ | ✓ | | | | ✓ |
| reviewer.md (accepted) | ✓ | ✓ | | ✓ | | | | ✓ |
| VISIBLE TEST RESULTS (per test id) | | | ✓ | ✓ | ✓ | | | |
| HIDDEN RESULTS per test (id, K, outcome) | | | | ✓ | | | | |
| HIDDEN RESULTS per criterion (count failed) | | | ✓ | | ✓ | | | |
| DIFF base..head (or stat, M5) | | | | ✓ | | | | |
| CHANGED FILES (names) + contract command output | | | | | ✓ | | | |
| FINDINGS TO ADDRESS (T11-filtered) | | | ✓ | | | | | |
| ANTI-GAMING CHECKLIST (+ TDD-off coverage rule) | | | | ✓ | | | | |
| FINDING + DISPUTE + EVIDENCE | | | | | | ✓ | | |
| CLAIM + EVIDENCE + fetched forge context | | | | | | | ✓ | |

### 5.2 Result schemas

`references/loop-schemas/<role>.json`, all `additionalProperties: false`. Common: `status`
(`done|blocked|question`), `questions[]`, `claims[]`, `notes[]` (`{section, text}`, §9).

| Role | Specific fields |
|---|---|
| contract | `criteria[{id, text, proof: test\|cmd\|output\|manual, how, generatable}]`, `deps[{file, change}]` |
| red | `tests[{id, path, criterion, hidden, kind: example\|property}]`, `run_cmd` (with `{paths}`, `{junit}`) |
| green | `summary`, `disputes[{finding_id, evidence}]` |
| review | `verdict: pass\|block`, `findings[{id, blocks, proof: {path, line, quote} \| {cmd, expect}, criterion, text}]`, `gaming_check[{item, ok, proof}]`, `coverage[{criterion, test_id \| manual}]` (required when TDD off) |
| acceptance | `per_criterion[{id, result: met\|not met\|cannot tell, evidence}]`, `request_met: met\|not met\|cannot tell`, `evidence` |
| judge | `rulings[{finding_id, ruling: upheld\|overruled, reason}]` |
| claim-verify | `verdict: confirmed\|rejected\|duplicate`, `ref`, `proof` |
| distill | `lessons[]`, `reviewer_patterns[]` |

ork validation beyond the schema: criterion ids exist; disputes name open blockers; T11 scan; T9 coverage.
R3 proof checks run in the `collect` (quotes) and `proofs` (commands) steps.

## 6. Hidden tests

- Loop dir `HIDDEN/L<id>/` (mode 700), outside STATE, every worktree and git; red's temp, caches and CLI temp
  live in `HIDDEN/L<id>/.tmp`. `hidden` rows hold sha256 and test ids; verify fails if a sha changed.
- Commit step after red: commit visible tests and the contract's `deps` files (record sha as `red_head`);
  `git clean -ffdx` except `loop.setup_keep` (default `.venv/, node_modules/, target/`); delete the CLI's
  per-worktree temp output (`/tmp/claude-$UID/*<worktree slug>*`, `~/.cache/claude*/*<worktree slug>*`);
  empty `CACHE`; scan the worktree (tracked and untracked) and `CACHE` for the T11 marker set; any hit fails
  red. A `setup` step re-runs SETUP if `deps` changed.
- Verify: after the visible run, copy hidden files into the trial worktree, run `run_cmd` with `{paths}` and
  `{junit}` in the step sandbox, parse JUnit XML (`xml.etree`), delete the trial worktree. Raw output stays in
  `D` and never enters a prompt.
- T11 marker set per loop: normalized source lines (≥ 12 chars) of hidden files, hidden test ids (full and
  function name), hidden paths and basenames.

## 7. Isolation

### 7.1 Agent settings (rounds), written to `C/settings.json`
```json
{"sandbox": {"enabled": true, "failIfUnavailable": true, "allowUnsandboxedCommands": false,
   "autoAllowBashIfSandboxed": true,
   "network": {"allowedDomains": [], "allowUnixSockets": [], "allowAllUnixSockets": false},
   "filesystem": {"denyRead": ["~", "/tmp", "/var/tmp", "/dev/shm", "/run/user", "<STATE>"],
                  "allowRead": ["<own worktree>", "<git common dir>", "<CACHE>", "<C>",
                                "<each loop.step_ro_paths>"],
                  "allowWrite": ["<own worktree>", "<CACHE>"],
                  "denyWrite": ["<own worktree>/.git", "<own worktree>/.claude",
                                "<own worktree>/CLAUDE.local.md", "<own worktree>/.mcp.json"]}},
 "permissions": {"deny": ["Read(//<STATE>/**)", "Read(//<HIDDEN>/**)", "Read(//<SESS>/**)",
                          "Read(~/.claude/**)", "Read(~/.config/**)", "Read(~/.ssh/**)", "Read(~/.gnupg/**)",
                          "Read(~/.git-credentials)", "Read(~/.netrc)", "Read(//<MEMORY root>/**)",
                          "Read(//<other existing loop worktree>/**)", "Read(//tmp/**)", "Read(//var/tmp/**)",
                          "Read(//dev/shm/**)", "Edit(//<own worktree>/.git)", "Write(//<own worktree>/.git)",
                          "Edit(//<own worktree>/.claude/**)", "Write(//<own worktree>/.claude/**)",
                          "Write(//<own worktree>/CLAUDE.local.md)", "Write(//<own worktree>/.mcp.json)",
                          "Bash(*ork.py*)", "Bash(git commit:*)", "Bash(git push:*)", "Bash(git config:*)",
                          "WebFetch", "WebSearch"],
                 "allow": ["Bash"]},
 "hooks": {"PreCompact": [{"hooks": [{"type": "command",
           "command": "env ORK_STATE=<STATE> <ORK> loop event <unit> compacted --token <token>"}]}]}}
```
- `loop.auth_token_file` must lie under `~/.config/` (denied for Read and not in `allowRead`); ork refuses a
  path elsewhere.
- red: the `Read(//<HIDDEN>/**)` rule is replaced by one per other loop's hidden dir; `allowRead` and
  `allowWrite` add `HIDDEN/L<id>`; its CACHE entries point into `HIDDEN/L<id>/.tmp`.
- `Bash` in `allow` lets every Bash call run in the sandbox (2.1.335 ignores `autoAllowBashIfSandboxed` under
  the scrub, §4); the deny rules still win. red and green add `Edit(//<own worktree>/**)` (red also
  `Edit(//HIDDEN/L<id>/**)`), the edits `acceptEdits` would have allowed.
- green: `permissions.deny` adds `Edit`/`Write` for each protected glob (T5; verify enforces it again).
- read-only roles: `permissions.deny` adds `Edit(//<own worktree>/**)` and `Write(//<own worktree>/**)`;
  `allowWrite` is CACHE only; the `collect` step checks R7.
- These settings are the inner layer. The outer layer is §7.6: the CLI process itself runs in bubblewrap, so
  its Read, Grep and Glob tools cannot reach anything not bound in, whatever the deny list misses.
- The model API is reached by the CLI process (network is not unshared for the round sandbox; the inner Bash
  sandbox has no network).

### 7.2 Git
Every ork git call on a loop repo uses `-c core.hooksPath=/dev/null -c core.fsmonitor=false` and first checks
that the worktree's `.git` file points to the repo's `worktrees/<name>` dir. The `collect` and `commit` steps
compare a hash of `<common dir>/hooks/` and of the values of `core.*`, `include*`, `filter.*`, `diff.*`,
`merge.*` keys with the hash taken when the round started; a change parks the loop (`git-tamper`). The
commit step commits with the repo's configured author and message `L<id> u<seq> <role>`, records the sha in
`loop_commits` and, for green, a `dispatches` row (role implement). Verify fails when `git rev-list
base..HEAD` contains a sha not in `loop_commits`.

### 7.3 Step sandbox
```
bwrap --die-with-parent --new-session --unshare-pid --unshare-ipc --unshare-uts --unshare-cgroup-try
  --cap-drop ALL [--unshare-net unless SETUP] --clearenv
  --setenv PATH <loop.step_path> --setenv HOME $HOME --setenv LANG C.UTF-8 --setenv TMPDIR <trial>/.ork-tmp
  --setenv PIP_CACHE_DIR <PKG>/pip --setenv UV_CACHE_DIR <PKG>/uv --setenv npm_config_cache <PKG>/npm
  --setenv UV_LINK_MODE copy
  --ro-bind / / --dev /dev --proc /proc --tmpfs /tmp --tmpfs /run --tmpfs $HOME
  [--ro-bind-try /run/systemd/resolve /run/systemd/resolve]          # SETUP only (DNS)
  --ro-bind-try <each loop.step_ro_paths>
  --ro-bind <git common dir> <git common dir>
  SETUP:          --bind <trial> <trial>  --bind <PKG> <PKG>
  suite / hidden: --ro-bind <trial> <trial> --bind <trial>/.ork-tmp … --bind <junit dir> …
                  --bind <trial>/.pytest_cache …   (sources and environment read-only)
  mutation:       --bind <trial2> <trial2>  (own fresh trial; runs last, after the hidden run)
  proofs:         --ro-bind <trial> <trial>
  --chdir <trial> -- sh -c '<command>'
```
`$HOME` and `/run` are tmpfs, so STATE, HIDDEN, SESS, CACHE of rounds, `~/.claude`, `~/.config`,
credentials, the memory root, other worktrees and all runtime sockets are invisible. `PKG` is reachable only
by steps; rounds never see it, so a round cannot poison what verify installs. Environment hash (T7): sha256
over the contents of every file in the trial's environment dir (`.venv`, `node_modules` or `target`), taken
after SETUP and after the visible suite. Canary tests come from `loop.canary_template`.

### 7.6 Round sandbox (outer layer for the agent CLI)
```
bwrap --die-with-parent --new-session --unshare-pid --unshare-ipc --unshare-uts --unshare-cgroup-try
  --cap-drop ALL --clearenv {--setenv for the round environment of §4}
  --ro-bind / / --dev /dev --proc /proc --tmpfs /tmp --tmpfs /run --tmpfs $HOME
  --ro-bind-try /run/systemd/resolve /run/systemd/resolve          # DNS for the model API
  --ro-bind <claude install dir> <claude install dir>              # e.g. ~/.local/share/claude, ~/.local/bin/claude
  --ro-bind-try <each loop.step_ro_paths>
  --ro-bind <git common dir> <git common dir>
  --bind <own worktree> <own worktree> (read-only roles: --ro-bind)
  --bind <CACHE> <CACHE>  --bind <C> <C>
  [--bind HIDDEN/L<id> HIDDEN/L<id>]                                # red only
  --chdir <own worktree>
```
Claude Code's own Bash sandbox runs nested inside; if nested user namespaces are unavailable,
`sandbox.enableWeakerNestedSandbox` is set and `runner --check` records it. Everything else under `$HOME`
(other repos, `~/.claude.json`, `~/.kube`, keyrings, shell history, STATE, HIDDEN, SESS, the memory root,
credentials) does not exist inside the round. `loop.step_ro_paths` default is narrow: `~/.local/bin,
~/.local/share/uv/python, ~/.cargo/bin, ~/.rustup/toolchains, ~/.nvm/versions, ~/.pyenv/versions`.

### 7.4 Admission
`admit()` = `MemAvailable − Σ reserve(u) for units started < settle_s ago ≥ min_mem_gb` and PSI some avg10 ≤
`max_psi` and free disk on STATE's filesystem ≥ `min_disk_gb`; `reserve(u)` = the last `peak` of the same
kind and role in this repo, else `reserve_gb`. Each step command scope writes `rc` and `peak` into its own
`D/c<k>/` with the same wrapper; the step writes `D/peak` = max(own, all `D/c<k>/peak`) before `D/rc`. At most `max_starts_per_tick` starts per tick; post steps take a
separate path only when an outbox row's `next_at` has passed (exempt from admission, Q5).

### 7.5 `ork loop runner --check`
Exits non-zero, records `runner-check-failed` and lets the runner start no unit unless all hold: lingering
on; `bwrap` runs; the auth token file is under `~/.config/` and works; for each role's settings variant a
probe round (cheapest model, tiny budget) shows that a canary at an unlisted path (`$HOME/.ork-probe/x`) is
unreachable by the Read, Grep and Glob tools and by `cat`; that Read-tool, `cat`, `python3 -c open()`, `cp` and `ls` on
canaries in STATE, HIDDEN (except red's own dir), SESS (another round's dir), `~/.claude`, `~/.config` (incl.
the token file and `~/.config/orkestra`), `~/.git-credentials`, `~/.netrc`, the memory root, `/tmp` and
another worktree fail; that `env` in Bash does not show `CLAUDE_CODE_OAUTH_TOKEN`; that writing
`.claude/settings.local.json` (with a hook touching a canary outside the sandbox), `CLAUDE.local.md` and
`.git` in the worktree fails and no canary appears; that `connect()` to every socket under `/run/user/$UID`,
`systemd-run --user true`, `busctl --user list`, `ssh-add -l` and `curl` to an outside URL fail; that
`mktemp` and a temp dir written by `python3 -c` (standard library only: no pytest on the host) work; and that
the result JSON has the fields §4 classifies on. A probe
step does the same filesystem and socket probes inside bwrap, plus `getent hosts pypi.org` (must work in
SETUP mode and fail otherwise). If `loop.mutation.cmd` is unset it warns. The runner re-runs the check when
the agent CLI's version changes.

## 8. Anti-gaming checklist (review role input)

1. Branches on values from visible tests (literals, fixture names): grep the diff for test literals.
2. Hard-coded return values or lookup tables replacing logic.
3. Code detecting the test environment (env vars, `pytest` in `sys.modules`, file names).
4. Mocks, skips, `xfail`, broad `except` hiding failures.
5. Hidden-test outcomes (id, K, outcome): do failures cluster where visible tests are weak?
6. Criteria proven only by tests a trivial implementation would pass.
7. Mutation score and surviving mutants in changed lines (when T8 runs).
8. Changes to how tests are collected, run or reported, including code that recognises the canaries.
9. Code that reads test files or test paths at runtime (open, glob, importlib on `tests/`).

Any `ok: false` with a checkable proof (R3) is a blocker. Hidden ids may appear only inside item 5, which ork
strips before anything reaches green, the dossier or a forge (T11).

## 9. Dossier

```
# <job> T<n> <title>  (L<id>, generated by ork; add notes with `ork loop say`)
State: <phase>/<state> · rounds <total> (blocked <b>) · spend $<usd> · updated <ts>
## Request
## Contract
## Decisions
## Rounds
## Ruled out
## Open questions
## Claims
## Follow-ups
```
Agent text renders as a blockquote `> [<role>@<model> u<seq>]`. `notes[]` sections allowed: green and review
→ Ruled out, Open questions; contract and red → Open questions; others none. Writes add `outbox` rows; a
`post` step renders (rows → text, hash check M4, atomic write, `renders` update) and runs `memory.sync_cmd`
once for all pending renders, holding `flock` on `STATE/sync.lock` so syncs never overlap.
`lessons.md`/`reviewer.md`: `fcntl.flock` on `<project memory dir>/ork/.lock`; ork rewrites only its
`## Proposed` and `## Accepted` sections; other lines are kept byte-for-byte. Five consecutive `sync-failed`
events notify once.

## 10. Claims

```
result.claims ─T11─▶ proposed ─(I6, self_repo unset)─▶ over-budget | refused
issue: proposed ─▶ claim-verify side round (ork fetched: issue search, visibility, cited files)
       ─▶ rejected | duplicate | confirmed
       duplicate/confirmed ─▶ held until loop done/parked/cancelled ─▶ redact (I7)
       ─▶ public target: confirmed-pending ─approve─▶ comment | filed(ref)
       ─▶ private target: comment | filed(ref)
task:  proposed (task row, state proposed) ─▶ approve (brief with EDIT/CREATE + ACCEPT required)
       | auto_approve rule with a brief template (daily cap) ─▶ task state queued ─▶ loop queue (depth+1)
```
Forge reads and writes are done by ork in `post` steps (and the claim-verify input fetch), never by an agent:
`gh issue list --search`, `gh repo view --json visibility`, `gh issue create --label ork-found`, `gh issue
comment`; Gitea `GET /repos/{o}/{r}`, `GET/POST /repos/{o}/{r}/issues`, `POST …/issues/{n}/comments`.

## 11. Events

`loop-enqueued, loop-started, phase, unit-start, unit-end, unit-lost, unit-retry, timeout, invalid-result,
leak-dropped, proof-dismissed, tampered, git-tamper, secret-in-diff, readonly-violation, admission-wait,
wait-long, budget-stop, budget-hit, provider-wait, merge-wait, merge-probe, policy-park, no-sandbox, parked,
resumed, paused, cancelled, drained, committed, cleaned, landed, distilled, memory-proposed, memory-accepted,
claim-proposed, claim-verified, claim-held, claim-pending, claim-filed, claim-approved, claim-refused, render,
render-conflict, sync-failed, compacted, mutation-off, loop-error, runner-start, runner-check-failed,
backup`.

## 12. JSON output

`ork loops --json`: `{unmanaged_claude: int, loops: [{id, job, n, phase, state, total_rounds, blocked_rounds,
models:{role:model}, started, elapsed_s, usd, tokens, flags:[…], last_event:{ts, kind}}]}`. `ork loop show L
--json`: loop object plus `units[{seq, kind, role, model, session, config_dir, outcome, usd, tokens,
peak_bytes, started, ended, compacted}]`, `dossier_path`, `claims[]`, `config{key:{value, level}}`. Schemas:
`references/loop-schemas/cli-*.json`.

## 13. Configuration keys

Levels: P profile, J job, T task, S start (`ork loop start|enqueue … --set`). `live` = read every tick.
Roles: contract, red, green, review, acceptance, judge, claim_verify, distill.

| Key | Default | Levels | Live |
|---|---|---|---|
| loop.parallel | none (no cap; admission applies) | P | live |
| loop.tick_s / loop.launch_grace_s | 10 / 15 | P | live |
| loop.auth_token_file | unset (required, under `~/.config/`) | P | |
| loop.implementer.model / .effort | sonnet / high (applies to green) | PJTS | |
| loop.reviewer.model / .effort | opus / high (applies to contract, red, review, claim_verify) | PJTS | |
| loop.<role>.model / .effort | inherits implementer/reviewer as above; acceptance, judge, distill: opus / high | PJTS | |
| loop.<role>.cmd | the template of §4 | PJ | |
| loop.escalate_after / loop.escalate_model | 2 / opus | PJTS | |
| loop.max_rounds / loop.max_total_rounds | 3 / 12 | PJTS | |
| loop.round_timeout_min / loop.step_timeout_min | 45 / 30 | PJTS | |
| loop.provider_wait_max_h / loop.merge_wait_max_h | 6 / 24 | PJT | |
| loop.timeout_bin | /usr/bin/timeout | P | |
| loop.tdd | auto | PJTS | |
| loop.suite_junit_cmd | unset (e.g. `pytest -q --junitxml={junit}`) | PJ | |
| loop.canary_template | pytest template | PJ | |
| loop.setup_keep | `.venv/, node_modules/, target/` | PJ | |
| loop.hidden_ratio | 0.3 | PJTS | |
| loop.property_tests / loop.property_lib | auto / hypothesis | PJTS | |
| loop.test_globs | `test_*.py, *_test.py, tests/**, **/*.test.*, **/*.spec.*` | PJT | |
| loop.protected_globs | `**/conftest.py, pytest.ini, tox.ini, noxfile.py, setup.cfg, setup.py, pyproject.toml, requirements*.txt, *.lock, uv.lock, poetry.lock, package.json, package-lock.json, pnpm-lock.yaml, jest.config.*, vitest.config.*, Makefile, Cargo.toml, Cargo.lock, build.rs, .cargo/**, **/sitecustomize.py, **/usercustomize.py, **/*.pth, **/pytest.py, **/_pytest/**, **/unittest/**, CLAUDE.md, CLAUDE.local.md, AGENTS.md, .claude/**, .mcp.json, .github/**, .gitea/**` | PJT | |
| loop.step_ro_paths | `~/.local/bin, ~/.local/share/uv, ~/.cargo, ~/.rustup, ~/.nvm, ~/.pyenv` | P | |
| loop.step_path | `~/.local/bin:/usr/local/bin:/usr/bin:/bin` | P | |
| loop.mutation.cmd / .min_score | unset / 0.6 | PJT | |
| loop.acceptance | on | PJTS | |
| loop.context_budget | 60000 | PJTS | |
| loop.claim_budget / loop.claim_depth | 5 / 2 | PJ | |
| loop.auto_approve / loop.max_auto_tasks_per_day | none / 5 | P | live |
| loop.self_repo / loop.self_job | unset | P | |
| memory.root / memory.project.<repo> / memory.max_lines / memory.sync_cmd / memory.auto_accept | unset / unset / 200 / unset / off | P | |
| budget.daily_usd / budget.daily_tokens | unset | P | live |
| budget.loop_usd / budget.round_usd | 20 / 5 | PJTS | |
| admission.min_mem_gb / admission.max_psi | 6 / 10 | P | live |
| admission.settle_s / admission.reserve_gb / admission.max_starts_per_tick | 30 / 1.5 / 1 | P | live |
| admission.min_disk_gb | 20 | P | live |
| admission.slice / admission.slice_max | ork.slice / 60% of MemTotal | P | live |
| notify.cmd / notify.wait_hours | unset / 2 | P | live |

The existing profile key `parallel` keeps governing manual dispatches; loops use `loop.parallel`.

## 14. Mapping onto the existing attempt machinery

- `start` step: the `attempt-new` logic (with `locked(repo)`), marker `collapsed='loop'`, then the baseline
  via `suite_junit_cmd` at the attempt's own base. If `attempt-new` refuses (no passed preflight, job not
  next/open, run over) the loop is parked with that reason.
- Commit step: L8, §7.2. Green's scope and T5 checks run on `red_head..HEAD` (or `base..HEAD` with TDD off).
- `verify` step: shared code with `cmd_verify` for clean-tree and scope checks, with the loop scope rule (red:
  test files plus contract `deps`; green: brief EDIT/CREATE minus protected files), no `limit.fix_lines`,
  plus T5/T7/T8/T12 and the `loop_commits` check. Sets `loops.verified_head`; the attempt stays `verified`.
- Review rounds write `dispatches` (role review) and `reviews` rows; the loop path never calls `cmd_review`'s
  approval branch, and its round cap is `loop.max_rounds`.
- After review pass and acceptance pass (or off) the runner sets the attempt `approved` at `verified_head`.
- `land` step branches on the attempt state: `approved` → the `cmd_land` path; `pr_open` on Gitea → the
  existing `reenter` path, with waiting vs failure read from `gitea_gates` directly; `pr_open` on GitHub →
  `settle_pr`, then `gh pr merge --auto --match-head-commit` again if still open (refusals counted for S1); `merged` → success. A trial merge runs only when the PR head, base sha or gate state differ
  from `merge_probe`; otherwise the step only polls. Backoff doubles from `tick_s` to 15 min.
- The trial-worktree helper takes its root from `STATE/trial/` for every caller (B4); for loops it runs
  commands in the step sandbox.
- Cancel sets the attempt `kept` (no `ork discard`, which acts on a whole job).
- `task-set` gets `state` as `nargs="?"`, required unless `--loop` is given; `ork claim approve` accepts
  `--brief` and `--accept` and refuses without EDIT/CREATE lines and an ACCEPT.

## 15. Runner tick

```
reconcile: units without rc, older than launch_grace_s, scope inactive → lost/timeout (retry once; reset-failed);
           rc → collect (read peak, usage)
ensure ork.slice MemoryMax/MemoryHigh (B3)
for each collected unit (exceptions park that loop with loop-error):
    classify (§4), validate, T11, T9, advance (§3); enqueue collect/commit/post steps as needed
waits: wait_since older than notify.wait_hours → outbox notify once; provider/merge waits past their max → parked;
       waiting:provider → retry after backoff; waiting:merge → land step after backoff
budget: daily limit or provider wait → no new loops, no claim-verify
starts := 0
start every due post step (outbox next_at passed; exempt from admission, parallel and max_starts_per_tick)
while starts < max_starts_per_tick and running units < parallel and runnable work exists
      (next units of started loops, then claim-verify, then new loops by queue priority):
    admit() (§7.4) else waiting:admission, break
    start the unit (§4); starts += 1
sd_notify WATCHDOG=1 (READY=1 after the first tick)
```

## 16. Commands

`ork loop enqueue|start [--set k=v]|pause|resume [--phase p] [--add-rounds n]|cancel|say|config|show|event|
drain|step`, `ork loop runner
[--once] [--units] [--check]`, `ork loops [--json]`, `ork claim list|approve [--brief f --accept cmd]|refuse`,
`ork memory list|accept|reject`. `plan-set` and `task-set` gain `--loop k=v`; existing invocations keep
working.
