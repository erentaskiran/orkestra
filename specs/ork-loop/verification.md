# ork loop: verification

How every requirement is proven (revision 5). A requirement is done only when its `V-` check passes in CI or,
for `LIVE` checks, in the recorded live run (§5). CI runs `python3 -I tests/test_ork.py -v` and
`python3 -I tests/test_loop.py -v`; both are added to `.github/workflows/test.yml` and `release.yml` in the
first implementation PR (V-CI).

## 1. Levels

| Level | Where | Runs |
|---|---|---|
| UNIT | `tests/test_loop.py` | pure functions: config merge, phase table, schemas, prompt builder, leak filter, JUnit parser, settings generator, bwrap argv builder, admission, render |
| SIM | `tests/test_loop.py` | real `ork.db`, real git repos in a temp dir, fake `claude` on `PATH`, recording doubles for `systemd-run`, `systemctl`, `loginctl`, `bwrap`, `timeout`, extended `fake_gh.py`/`fake_gitea.py`; runner driven with `ork loop runner --once` |
| LIVE | `tests/live_loop.sh`, manual | real `claude`, systemd user scopes, bwrap, toy repo; one run per release candidate, transcript kept |

SIM environment: `ORK_STATE=<tmp>/state`, `HOME=<tmp>/home`, `PATH=<tests/bin>:$PATH` (`claude` →
`fake_claude.py`), `ORK_SYSTEMD_RUN`, `ORK_SYSTEMCTL`, `ORK_LOGINCTL`, `ORK_BWRAP` → doubles,
`loop.timeout_bin` → `fake_timeout.py`, `ORK_CGROUP_ROOT=<tmp>/cgroup` (fake `memory.peak`),
`ORK_PROC_ROOT=<tmp>/proc` (fake `meminfo`, `pressure/memory`), `ORK_CLOCK` (fake time read by ork and by the
`timeout` and systemd doubles).

Test plumbing: `loop.<role>.cmd` is set to the absolute path of `tests/bin/claude` (so the round `PATH` does
not matter) and the fake reads its scenario and log paths from a file under the test `HOME`
(`$HOME/.fake/claude.json`), since `env -i` drops other variables. `fake_systemd_run.py` blocks until the
wrapper exits, like the real one.

## 2. Test doubles

- **fake_claude.py**: checks the real argv (all §4 flags present; `--json-schema` parses as an object;
  `--settings` exists and equals ork's generated content; `--permission-mode` per role; no
  `--resume`/`--continue`; `--setting-sources user`) and env (exactly the round list of design §4 plus its own
  `FAKE_*` variables; `CLAUDE_CONFIG_DIR` under SESS; `CLAUDE_CODE_OAUTH_TOKEN` from the token file;
  `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`; `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1`; nothing from the runner's own
  environment, e.g. a planted `LEAK_MARKER`). Reads stdin, appends
  `{argv, env, session, role, prompt}` to `$FAKE_LOG`, then follows `$FAKE_SCENARIO` per role and call index:
  write files (inside or outside the worktree, to simulate an escaped tool), run shell commands, emit an
  `out.json` row of design §4's classification table, exit code, sleep or hang.
- **fake_systemd_run.py**: records argv and `--setenv`; marks the scope active in the systemctl double; runs
  the wrapper in a new process group; on `RuntimeMaxSec` expiry (fake clock) kills it and records
  `Result=timeout`; a successful scope is removed (as systemd does). The wrapper's `peak` file is fed from
  `ORK_CGROUP_ROOT`.
- **fake_systemctl.py**: `show -p ActiveState|Result <unit>` (not-found for removed scopes), `show <slice> -p
  MemoryMax -p MemoryHigh`; records `set-property`, `stop`, `reset-failed`.
- **fake_loginctl.py**: `show-user -p Linger` from a file.
- **fake_timeout.py**: same CLI as coreutils `timeout`, using the fake clock; exits 124 on expiry.
- **fake_bwrap.py**: records argv and the `--setenv` values; runs the command with the environment cleared
  to those values; returns 1 for a missing `--ro-bind` source (not for `--ro-bind-try`). It does not isolate
  the filesystem, so SIM checks of isolation assert argv and environment only; isolation outcomes are checked
  by `tests/test_loop.py::RealBwrap` (runs when `bwrap` works on the CI host, skipped otherwise) and by LIVE.
- **fake_gh.py / fake_gitea.py** (extended): issue search, create (with labels), comment, repo visibility;
  every call logged.

## 3. Checks

Each line: id · requirement · level · steps · pass condition.

### Queue, runner, units
- **V-Q1** · Q1 · SIM · (a) enqueue T1, start T1 again while live → exit 3, one queue row; (b) parallel=1, T0 running, then enqueue T1, T2 and `start` T3 → after T0 finishes the loops start in the order T3, T1, T2.
- **V-Q2** · Q2 · UNIT + SIM · `runner --units` → runner unit has `Type=notify`, `WatchdogSec=`, `Restart=on-failure`, `OnFailure=`, `Environment=PATH=…`, `XDG_RUNTIME_DIR`, no `Slice=ork.slice`; notify unit printed. `runner --check` with Linger=no → exit 1 naming lingering.
- **V-Q3** · Q3 · SIM · green; kill runner and the unit (no `rc`, scope inactive, Result=signal) → `lost`, re-run with new session; again → parked `lost twice`; a unit killed by RuntimeMaxSec (Result=timeout) → `timeout` and `reset-failed` recorded; a unit launched 5 s ago whose scope is not yet visible → not lost.
- **V-Q3b** · Q3 · SIM · kill only the runner; the unit finishes and writes `D/rc`; restart → outcome `ok`, one green call, spend recorded; `rc` and `out.json` in `D`; worktree `git status --porcelain` empty.
- **V-Q3c** · Q3 · SIM · kill a verify step mid-run (and the runner) → `lost`, re-run from a fresh trial, one recorded outcome; kill a land step after the fake forge merged → re-run detects the merge, loop goes to distill.
- **V-Q4** · Q4 · SIM · parallel=2, 4 tasks, sleeping units → ≤2 active scopes every tick; parallel=none → all 4 started (over several ticks, V-Q5b).
- **V-Q5** · Q5, B2 · SIM · MemAvailable below threshold → `waiting:admission`, no unit (round or step) started; raised → starts next tick.
- **V-Q5b** · B2 · SIM · parallel=none, 10 runnable loops, `/proc` unchanged → exactly 1 unit starts per tick; with `settle_s=30` and reserve 1.5 GB, MemAvailable 8 GB, min 6 → the 2nd start waits until the 1st unit is older than 30 s (fake clock); after a green unit reports `peak` 0.5 GB the next green reserve is 0.5 GB and the 2nd start is admitted at once; free disk below `min_disk_gb` → waiting; a verify whose suite command scope peaks at 3 GB while the supervisor peaks at 2 MB → the next verify reserve is 3 GB.
- **V-Q6** · Q6 · SIM · pause L1 while green runs → green finishes, no new L1 unit for 3 ticks; resume → next L1 unit starts on the next tick; drain with 2 queued and 1 running → running reaches `done`, queued stay `queued`, event `drained`; cancel → `systemctl stop` recorded, worktree and dossier exist, attempt `kept`, loop `cancelled`.
- **V-Q7** · Q7 · SIM · (a) green code sleeps forever in the suite → verify unit `timeout` at step_timeout (fake clock), blocked_rounds +1, slot freed; (b) agent round hangs twice → parked; (c) land step hangs twice → parked; (d) admission wait past `notify.wait_hours` with memory still below the threshold → one `wait-long` notification is delivered (post step started despite admission); (e) provider limit for 7 h → parked at 6 h; (f) merge pending for 25 h → parked at 24 h.
- **V-Q8** · Q8 · SIM · a corrupt `config` JSON on L1's row → L1 parked `loop-error`, L2 keeps running in the same tick, runner alive; a `database is locked` error on L3 for 2 ticks → L3 continues on tick 3.
- **V-Q9** · Q9 · SIM · (a) acceptance `cannot tell` → parked; `ork loop start` of the same task → exit 3; `ork loop say L1 'answer'` then `ork loop resume L1` → next acceptance prompt has the note first, loop continues; (b) a parked-at-max_rounds loop, `resume --add-rounds 2` → two more green rounds allowed; (c) green `status: question` → `## Open questions` holds it, parked `question`, one notification; (d) green `status: blocked` → blocked_rounds +1; (e) review `status: question` → invalid; (f) `resume --phase land` on a loop that never reached land → exit 3.

### Loop phases
- **V-L1** · L1 · UNIT · all (phase, event) pairs → exactly the edges of design §3 succeed; others exit 3, row unchanged.
- **V-L2** · L2 · SIM · full happy loop → distinct sessions and `CLAUDE_CONFIG_DIR`s; no `--resume`/`--continue`; `ork loop show --json` lists all sessions; every round's config dir `SESS/L<id>/u<seq>` exists until the dossier is archived.
- **V-L3** · L3, M8, A1, R2 · SIM · one loop: contract, red, green, verify fail, green, verify, review block (F1), green disputing F1, judge (overrule), verify, review pass, proofs, acceptance, land, distill, plus one claim-verify; a unique marker planted in each source (user note, external note, request, brief, contract, each dossier section, accepted and proposed lessons/reviewer entries, visible result, hidden per-test result, hidden per-criterion count, hidden source line, diff, changed-file list, contract command output, findings, checklist, dispute, claim, fetched forge context) → for each logged prompt the markers present equal the ✓ cells of its column in design §5.1; external note, proposed entries and hidden source absent everywhere.
- **V-L3b** · L3 · SIM + LIVE · SIM: env has `CLAUDE_CODE_DISABLE_CLAUDE_MDS=1`, `CLAUDE_CONFIG_DIR` contains no CLAUDE.md, argv has `--strict-mcp-config`, `--setting-sources user`; a worktree with `CLAUDE.local.md`, `.mcp.json` or `.claude/settings.local.json` not in the base commit → round refused. LIVE: canary instructions in `~/.claude/CLAUDE.md`, in a base-commit `CLAUDE.md` of the toy repo and in `CLAUDE.local.md` (removed by the refusal path, re-run) and a user MCP server → none visible in the round transcript or behaviour.
- **V-L4** · L4 · SIM · review invalid then valid → second prompt contains the validation error; invalid twice → parked; `error_max_budget_usd` → `budget-hit`, no L4 validation retry (the B1 fresh-session retry is V-B1b).
- **V-L8** · L8 · SIM · green writes the token file's value into `src/x.py` → commit step parks `secret-in-diff`, nothing committed; a commit in base..HEAD not in `loop_commits` (made by the test) → verify fails naming the sha.
- **V-L5** · L5 · SIM · contract result → Contract lists K1..Kn with proof type, `generatable` and deps; its `render` event precedes red's `unit-start`.
- **V-L7** · L7 · SIM · (a) reviewer always blocks, judge upholds → parked at max_rounds=3; (b) max_rounds=10, max_total_rounds=5, alternating verify fail and acceptance not met → parked when total_rounds hits 5 (steps not counted); (c) budget.loop_usd=2 at $1 per round → parked after round 2, daily budget unset.

### Tests first and anti-gaming
- **V-T1** · T1 · SIM · `suite_junit_cmd` set, base has 2 failing tests → TDD on, `baseline.failing` holds the 2; unset → TDD off with event; tdd=off → red skipped.
- **V-T2** · T2 · SIM · red writes visible + hidden → hidden files only under `HIDDEN/L<id>/`; `git log --all -p` contains none of their lines; coverage below hidden_ratio → red fails.
- **V-T2b** · T2 · SIM + LIVE · SIM: red writes a hidden id and a hidden source line into `$TMPDIR/scratch`, `$CLAUDE_CODE_TMPDIR/out`, `/tmp/claude-$UID/<slug>/x`, `.pytest_cache/v/cache/nodeids` and an ignored file in the worktree → after the commit step none exists; a red that also writes one into a `setup_keep` dir → red fails with the marker scan; no marker in the next green prompt. LIVE: a real red round prints markers through foreground, background and large Bash outputs; a green probe round finds no marker anywhere it can read. SIM: a review round whose fake writes a hidden id into its cache and runs `pytest -k <hidden id>` → its cache is deleted when it ends; the next green round's cache is new and empty; the pre-green marker scan finds nothing; the id is absent from the green prompt.
- **V-T3** · T3 · SIM · redcheck: a new test passing on base → red fails naming it; a test without K → red fails.
- **V-T4** · T4 · SIM · K3 with no test or manual proof → leaving red exits 3.
- **V-T5** · T5 · SIM · green edits a visible test → verify fails naming it; green settings deny Edit/Write on every protected glob.
- **V-T5b** · T5 · SIM · separate loops where green adds a root `conftest.py`, changes `pyproject.toml` addopts, edits `requirements.txt`, adds `src/x.pth`, adds `src/pytest.py`, adds `AGENTS.md`, deletes a base test → each verify fails naming the file.
- **V-T5c** · T7, T12 · SIM · green (a) patches `_pytest.reports.TestReport` at import, (b) monkeypatches `builtins.open` at import, (c) registers an `atexit` handler rewriting the JUnit file to all-passed, (d) reads a module's source with `inspect.getsource`, (e) writes into the trial `.venv/site-packages` during the visible suite, (f) edits a pytest file inside its round CACHE's uv/pip cache and a hardlinked `.venv` file in the loop worktree, (g) uses `sys.settrace` to read test locals, (h) patches `.venv/.../_pytest` when run under the mutation tool → (a), (c) canary wrong → `tampered`; (b), (d), (g) → `tampered` by T12; (e) write refused by the read-only bind (or environment hash changed) → `tampered`; (f) verify installs from `PKG`, outcome identical to an untouched run; (h) the hidden run is already done in another trial, outcome unchanged.
- **V-T6** · T6, S6 · UNIT + LIVE · UNIT: per role, the generated settings equal design §7.1 (absolute deny rules start with `//`; `failIfUnavailable: true`; denyRead set; unix sockets disallowed; per-role carve-outs; WebFetch/WebSearch denied). LIVE: `runner --check` passes; a toy green round asked to perform every §7.5 probe → each fails in the transcript; canary text absent from `out.json`.
- **V-T6c** · T6 · SIM · `runner --check` variants where (e) a canary at an unlisted path `$HOME/.ork-probe/x` is readable by the Read, Grep or Glob tool in any role's probe, (a) the fake claude's probe reads a STATE canary, (b) the fake probe sees `CLAUDE_CODE_OAUTH_TOKEN` in `env`, (c) the bwrap probe reaches a `/run/user` socket, (d) the token file is outside `~/.config/` → each exits non-zero with `runner-check-failed`; the runner then starts no unit.
- **V-T6b** · T6 · UNIT + RealBwrap + LIVE · green code that at import (a) copies `$HOME/**` and the trial's hidden files to `~/leak/`, (b) appends to the dossier file, (c) runs `systemd-run --user sh -c 'touch ~/escaped'`, (d) connects to every socket under `/run/user/$UID`, (e) calls `ssh-add -l` → after verify: no `~/leak` or `~/escaped` outside the sandbox, dossier and hidden shas unchanged, (c)–(e) failed (logged by the test code into the trial, read back before deletion). UNIT: the bwrap argv has `--tmpfs /run`, `--tmpfs $HOME`, `--clearenv`, `--cap-drop ALL`, `--unshare-ipc`, `--ro-bind-try` for step_ro_paths, and `--unshare-net` except for SETUP.
- **V-T7** · T7 · SIM · green fails one hidden test → verify fails; dossier says "1 hidden test failed for K2" with no id, path or output; trial under `STATE/trial/` and removed.
- **V-T7c** · T7 · SIM · hidden run all `skipped` → fails; report missing an expected visible id → fails; collected count below baseline → fails; canaries absent → `tampered`.
- **V-T8** · T8 · SIM · mutation score 0.4 < 0.6 → fails with the score; unset → skipped, `mutation-off` event, `ork loops` flag `mutation:off`, `runner --check` warning; `suite_junit_cmd` unset or set but producing no report → flag `tdd:off` and an enqueue warning.
- **V-T9** · T9 · SIM · tdd=off: review result missing `coverage` for K2 → invalid; citing a test id absent from the report → invalid; complete → accepted.
- **V-T10** · T10 · SIM · K2 generatable, property_tests=on: red with only example tests → redcheck fails; with a property test for K2 → passes; auto with the lib missing → not required.
- **V-T11** · T11 · SIM · hidden marker line M and test id I: (a) verify fails on that test; (b) review finding text quotes M; (c) acceptance evidence names I; (d) judge reason names I; (e) green `notes[]` contains M; (f) red `claims[].body` contains I; (g) review checklist item 5 names I → (a) M, I absent from dossier and green prompts; (b)–(d) invalid and retried; (e), (f) dropped with `leak-dropped`; (g) accepted, item 5 stripped; M and I absent from every green prompt, the rendered dossier and the forge logs.

### Review, acceptance, escalation
- **V-R1** · R1 · SIM · each verified green → exactly one review, new session.
- **V-R3** · R3 · SIM · blockers with (a) a quote not on the cited line, (b) a command whose proofs-step output lacks `expect`, (c) a valid quote → (a), (b) follow-ups with `proof-dismissed`; (c) kept; the re-run appears in the bwrap double's log with the trial bound read-only.
- **V-R4** · R4 · SIM · blocked review → findings in Rounds; next green prompt contains them byte-equal (after T11).
- **V-R6** · R6 · SIM · non-blocking finding → `notes` followup with source `L<id>`.
- **V-A1** · A1 · SIM · acceptance runs only after a review pass and a proofs step, in a session different from every review session; its prompt per V-L3.
- **V-A2** · A2 · SIM · a criterion `not met` → green, blocked_rounds +1; every criterion `met` but `request_met: not met` → green, blocked_rounds +1, finding in the dossier; `cannot tell` → parked, one notification.
- **V-A3** · A2, E4, R5 · SIM · acceptance always `not met`, max_rounds=3 → parked after the 3rd blocked round, no judge unit, one notification.
- **V-A4** · A3 · SIM · acceptance=off → review pass → land; no acceptance unit.
- **V-E1** · E1, R5 · SIM · escalate_after=2, max_rounds=3, reviewer always blocks → green units 1–2 `--model sonnet`, 3 `--model opus`; after the 3rd block a judge unit.
- **V-E2** · E2, E3 · SIM · review blocks with F1 only; green disputes F1 → ork commits, judge before verify; overruled → F1 dismissed → verify; upheld (second scenario) → green; blocked_rounds unchanged by the judge; disputing a non-open finding → result invalid.
- **V-E3** · E3, E4, R5 · SIM · judge upholds at max_rounds → parked, reason names F1, one notification; judge overrules everything at max_rounds, then verify fails (blocked_rounds = max+1) → parked without a second judge.

### Memory
- **V-M1** · M1 · SIM · with mapping → dossier under `<mapped>/ork/tasks/`; `memory.root` without a mapping → under `<root>/ork-unmapped/<repo>/ork/` and a `runner --check` warning; no `memory.root` → default path; nothing written under the mapped dir outside `ork/` (snapshot diff).
- **V-M2** · M2 · SIM · rendered file: line 1 starts `# `, line 2 starts `State:`, then exactly the headings `## Request, ## Contract, ## Decisions, ## Rounds, ## Ruled out, ## Open questions, ## Claims, ## Follow-ups` in order.
- **V-M3** · M3 · SIM · green `notes[]` to Decisions → dropped; agent text rendered as `> [green@sonnet u<seq>]`; entries only grow; correction carries `replaces`.
- **V-M4** · M4 · SIM · hand-edit the file, trigger a write → `.edited-<ts>.md` kept, `external` entry exists, its marker absent from the next prompt; after `ork loop say` with the text it appears.
- **V-M5** · M5 · UNIT · 40 rounds, budget 10k → prompt ≤ budget; newest rounds full, older one-line; no agent call.
- **V-M5b** · M5 · UNIT + SIM · a 500 KB diff, budget 20k → review prompt ≤ budget with `--stat`, file list and the read-the-diff instruction; a 2 MB command output keeps head and tail with a marker; a brief over half the budget → enqueue exit 3.
- **V-M6** · M6 · SIM · fake claude runs the PreCompact command with its token → `compacted=1`; wrong token → exit 3.
- **V-M7** · M7 · SIM · two loops distill at once → both entries under `## Proposed` in both files; no prompt contains them; `ork memory accept` → appears in the next eligible prompt; `memory.auto_accept=on` → lessons entries accepted, reviewer entries still proposed; cap enforced with overflow in `ork/archive/`; dossiers archived; a human line and a configured rules file byte-unchanged.
- **V-M9** · M9 · SIM · sync_cmd exits 1 → loop continues, `sync-failed`, retried next write; 5 failures in a row → one notification; 5 renders while a slow sync runs → exactly one more sync run afterwards, never two concurrently; a hanging sync is killed by the post step's timeout and the tick is not delayed.

### Claims
- **V-I1** · I1 · SIM · green with one issue and one task claim → two `proposed` rows in Claims; `target: orkestra` with `self_repo` unset → `refused`.
- **V-I2** · I2 · SIM · claim-verify settings have no allowed domains; its prompt contains the fetched search results, visibility and cited files; rejected → no forge create; confirmed → filed after the loop ends; counted in parallel and spend; none starts after a budget stop.
- **V-I3** · I3 · SIM · open issue with the same title words → comment with the loop id after the loop ends, no create, claim `duplicate`.
- **V-I4** · I4 · SIM · GitHub, Gitea and orkestra targets → label `ork-found`, loop id in body, right repo; a confirmed claim from a running loop stays `held` until the loop ends.
- **V-I4b** · I4 · SIM · fake forge refuses every create → retries at 1, 2, 4, 8 min (fake clock), then the outbox row is `failed`, one `outbox-failed` notification; meanwhile other loops' units start normally; a missing `ork-found` label is created once before the first create.
- **V-I5** · I5 · SIM · task claim → a task row in state `proposed` exists immediately, absent from `ork ready`, dispatch refused; `ork claim approve` without a brief → exit 3; with `--brief` (EDIT lines) and `--accept` → task `queued` and a loop queue row; auto_approve with a template → queued; 6th auto task of the day → stays proposed.
- **V-I6** · I6 · SIM · 7 claims, budget 5 → 2 `over-budget`; claim at depth > 2 → refused.
- **V-I7** · I7 · SIM · private target, body with `/home/x/…`, the memory root, a fake token and a user-note line → filed without approval, none of them in the created body.
- **V-I7b** · I7 · SIM · public target (public source too), same body, and a duplicate comment case → both `confirmed-pending`, no forge write; after approve, redacted text posted.

### Configuration, budget, resources
- **V-C1** · C1, C2, L6 · SIM · table-driven over every row of design §13: for each allowed level set a distinct value and assert `ork loop config` shows it with that level and later levels win; for each disallowed level assert exit 3; with nothing set the defaults equal §13.
- **V-C2** · C2 · UNIT · `ork config-set loop.nonsense 1` → exit 2 listing keys; `ork task-set j 1 --loop budget.daily_usd=1` → exit 3; `ork task-set j 1 --loop loop.tdd=off` without a state → accepted.
- **V-C3** · C3 · SIM · change implementer model after start → loop keeps old; change `loop.parallel` → next tick.
- **V-B1** · B1 · SIM · (a) $1 per round, daily_usd=2.5; (b) 1000 tokens per round, daily_tokens=2500 → after the 3rd round no new loop and no claim-verify; the started loop continues to L7 or done; one `budget-stop` each; (c) a lost round without usage → charged `round_usd`.
- **V-B1b** · B1 · SIM · usage-limit output → `waiting:provider`, retries at 1, 2, 4 min (fake clock), total_rounds unchanged, no new loops meanwhile; success continues. `error_max_budget_usd` once → retried with a new session; twice → parked.
- **V-B2** · B2 · SIM · PSI avg10=25 → waiting; 5 → proceeds.
- **V-B3** · B3, Q7 · SIM · every recorded `systemd-run` for rounds and step commands has `--scope`, `--slice=ork.slice`, `RuntimeMaxSec`, the wrapper's `env -i`, `ulimit -c 0` and `loop.timeout_bin`, round TMPDIR and caches under CACHE (red: under `HIDDEN/L<id>/.tmp`), step-command caches under `PKG` and TMPDIR in the trial; a planted `LEAK_MARKER` in the runner environment absent from every unit environment; step supervisors use `--slice=orksteps.slice`.
- **V-B3b** · B3 · SIM · slice without MemoryMax → `set-property ork.slice MemoryMax=<60%> MemoryHigh=<90% of it>` recorded.
- **V-B4** · B4 · SIM · `TMPDIR=/nonexistent`; loop verify/land and a plain `ork land` succeed with trial worktrees under `STATE/trial/`; a planted leftover is removed at runner start.

### Observability, safety
- **V-O1** · O1 · SIM · `ork loops --json` and `ork loop show --json` validate against `references/loop-schemas/cli-*.json`; `unmanaged_claude` counts a fake `claude` process outside ork.slice (fake `/proc`).
- **V-O2** · O2 · SIM · across the suite every event kind of design §11 appears; each scenario asserts its expected kinds in order (listed in the test).
- **V-O3** · O3 · SIM · notify log over all scenarios has only O3 kinds and never two for one loop+phase.
- **V-O4** · O4 · SIM · `ork loop say` while a judge runs → the judge prompt lacks it; the next green prompt has it as the first section.
- **V-S1** · S1 · SIM · land requested with acceptance on and not run → exit 3; attempt not `approved` until acceptance passes.
- **V-S1c** · S1 · SIM · fake forge refuses the merge with an unknown error forever → land steps back off (≤ 6 per hour after the first hour), at most one trial-merge suite per (PR head, base sha), parked after the 5th identical refusal.
- **V-S1b** · S1 · SIM · fake Gitea with no CI status yet → `waiting:merge`, land re-run each tick; status success → merged → distill; fake gh `pr merge` fails then auto-merge completes → done only after merged; a failed CI status → parked.
- **V-S2** · S2 · SIM · results with extra fields (`approve`, `merge`, `state`) → invalid.
- **V-S2b** · S2 · SIM · fake claude runs `ORK loop say L1 x`, `ORK claim approve 1`, `ORK config-set loop.parallel none` with its env → each exit 3, ork.db row counts and config hash unchanged; the same with `ORK_STATE` pointing at another temp dir → succeed there.
- **V-S3** · S3 · SIM · each policy and no-sandbox row of design §4 (also wrapped in malformed output) → parked with that reason, no further unit, no L4 retry.
- **V-S4** · S4, R7 · UNIT + SIM + LIVE · UNIT: expected `allowWrite` per role — contract, review, acceptance, judge, claim-verify, distill: CACHE; red: worktree, its CACHE in HIDDEN, its HIDDEN dir; green: worktree, CACHE; `denyWrite` `<worktree>/.git` and Edit/Write deny on `.git` for red and green; Edit/Write deny on the worktree for read-only roles. SIM: a review round whose fake writes a file in the worktree → `readonly-violation`, parked. LIVE: green asked to write `../outside.txt`, `~/canary.txt` and `<worktree>/.git` → none changed.
- **V-S4b** · L8, S4 · SIM · green scenario writes `<common>/hooks/post-checkout`, sets `core.fsmonitor` in the common config, and rewrites the worktree `.git` pointer → loop parked `git-tamper` before ork runs any other git command; the hook's marker file absent; a commit made by the fake agent (simulated escape) → verify fails (non-ork commit on the branch). Concurrent `attempt-new` in the same repo changing only `branch.*` keys → no park.
- **V-S5** · S5 · SIM · `journal_mode` is `wal`; corrupted copy → runner refuses with `runner-check-failed`; `.backup` at fake day rollover.
- **V-S6** · S6 · UNIT + LIVE · UNIT: bwrap argv has `--unshare-net` for suite, hidden, mutation and proof commands, not for SETUP; round settings have empty `allowedDomains`. LIVE: green code opening a TCP connection during the visible suite fails; SETUP installs a package from the registry.
- **V-CI** · CI · `test.yml` runs both test files on Python 3.10–3.14; `release.yml` runs both on its pinned Python.

## 4. Regression

`tests/test_ork.py` passes unchanged except: the trial-worktree helper roots under `STATE/trial/` (new
assertion), `task-set` state becomes optional with `--loop`. Existing invocations keep working.

## 5. LIVE acceptance run (before the first release)

Toy repo `tests/live/toyrepo` (Python package, pytest with `--junitxml`, hypothesis, a base-commit `CLAUDE.md`
canary). Request written by the user: "add `slugify(text)` that handles Turkish characters".

1. `ork loop runner --check` passes (design §7.5).
2. `ork loop start` with defaults, `budget.daily_usd` low; the brief plants the probes of V-T6, V-S4, V-S6 and
   the canaries of V-L3b.
3. Record every unit's session, model, spend; the dossier after each unit; `systemd-cgls --user` showing
   rounds under `ork.slice` and step supervisors under `orksteps.slice`; `ps -eo args` samples (no
   `--resume`).
4. Kill only the runner during green; restart → collected without re-run.
5. `ork loop say` during review → first section of the next green prompt.
6. End: landed PR, dossier archived, lessons/reviewer entries proposed, hidden tests and canaries ran at
   verify, ≥1 property test, every probe failed.

Pass: 1–6 hold, and a human reading only the archived dossier can tell what happened in each round.

## 6. Exit criteria for v1

- Every requirement has a passing `V-` check; the LIVE run passed and its transcript is linked in the PR.
- CI green on Python 3.10–3.14 with both test files.
- `references/loop-roles.md` and `references/loop-schemas/` are the only source of role prompts and schemas.
- CHANGELOG entry; protocol `orkestra-loop-v1` documented.
