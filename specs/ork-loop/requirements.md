# ork loop: requirements

Status: draft for review, revision 5. Spec-driven: nothing in this feature is built until these three files
(`requirements.md`, `design.md`, `verification.md`) pass review.

## 1. Problem

Two real orkestra runs (2026-11-30 tilmach, 2026-12-02 beyin-1b) lost work and rules in the same places:

- The control loop was one long-lived LLM session. When it was compacted, rules written only in prose were
  forgotten (0 of 8 dispatches carried the RULES line after one compaction; a max-3-workers limit was broken
  after another). When it died (global OOM, harness restart), all in-flight work stopped. Nothing woke it for
  9 hours in one run.
- About 75% of worker launches in the second run bypassed `ork`, so no rule, cap or record applied to them.
- Machine limits were prose. Trial worktrees with multi-GB venvs were created in a RAM-backed `/tmp`; the
  workstation hit a global OOM in the middle of the user's meeting.
- Problems an agent noticed outside its task were lost unless the orchestrator happened to write them down.

The implement → review loop itself (brief-check, ACCEPT, review rounds, verified-head landing) held in both runs.

## 2. Goal

Add `ork loop`: an implement ↔ review loop that ork itself runs, outside any LLM conversation, so that:

1. No agent session lives long enough to be compacted. Every round starts a fresh session.
2. Everything a later round needs is in a persistent, per-project task dossier in the user's memory store
   (for the author: the Obsidian "beyin" vault), not in any session's context.
3. Tests are written before the code (TDD) whenever the repo can run tests, and the implementer cannot pass
   by fitting the code to the tests it sees, by changing how tests run, or by learning tests it must not see.
4. What the user asked for is checked against the result, not only against the brief.
5. Agents can propose issues and tasks. Issue claims are verified before they are filed, so problems noticed
   in passing turn into a self-improvement backlog for the project and for orkestra itself.
6. Any number of loops can run from a queue, within measured machine limits and a spend budget, and every
   setting can be changed per profile, job, task or start command.

## 3. Non-goals and known gaps (v1)

- Forking a stuck implementer into parallel approaches (to be discussed for v2).
- Replay and A/B runs of the same task with different settings (v2).
- Predicting a task's resource needs. Admission uses measurements only.
- A TUI. v1 ships `ork loops` / `ork loop show` text and `--json` output that a later UI (lanectl) reads.
- Long-running non-code jobs (model training). Out of scope; this spec does not prevent their loss on a
  harness restart.
- Replacing the orchestrator conversation. The orchestrator (or the user) plans and enqueues; ork runs loops.
- Known gap: work started outside ork (the ~75% bypass of run 2) is not governed by this spec. It is only
  counted (`ork loops` shows unmanaged `claude` processes) and seen by admission through its memory use.

## 4. Terms

- **Loop**: one task carried from contract to landing by ork. Id `L<n>`. One loop owns one ork attempt.
- **Round**: one fresh agent session with one role (contract, red, green, review, acceptance, judge,
  claim-verify, distill).
- **Step**: an ork-run, non-agent unit of a loop: `start`, `setup`, `commit`, `redcheck`, `verify`, `collect`,
  `proofs`, `land`, `post` (design.md §4). The runner's tick never waits on a repo lock and runs no subprocess
  except short calls with a timeout (`systemctl show`, `systemctl set-property`, `systemd-run` launches);
  everything else, including git, forge calls, `notify.cmd` and `memory.sync_cmd`, runs in steps.
- **Unit**: a round or a step.
- **Dossier**: the persistent markdown record of one loop in the memory store (section M).
- **Memory store**: a directory tree configured by `memory.root`; ork writes only below
  `<project memory dir>/ork/`.
- **Visible tests**: tests the implementer can read and run. **Hidden tests**: tests written in the red round
  that the implementer never learns about in any form: not their source, names, paths or per-test outcomes.
- **Blocked round**: a verify failure, a review `block`, or an acceptance `not met`. A judge ruling never
  adds a blocked round by itself.
- **Open blockers**: blockers of the latest blocking review not yet overruled; cleared when a review passes.
- **Blocker**: a review finding with `blocks: yes` and checked proof (R3). Everything else is a follow-up.
- **Claim**: an agent's proposal to open an issue or a task. Not filed or queued until verified (section I).
- **Protected files**: test files, test configuration, build and dependency manifests, interpreter start-up
  hooks, framework-shadowing modules, and agent instruction files (T5).

Requirement keywords follow RFC 2119. Each requirement lists how it is verified; the `V-` ids are defined in
`verification.md`. Every config key, default and allowed level is in design.md §13.

## 5. Requirements

### Q. Queue, runner and units

- **Q1** ork SHALL keep a loop queue in `ork.db`. `ork loop enqueue <job> <n>` adds a task at the back; `ork
  loop start <job> <n>` adds it at the front. A task already in a live loop SHALL be refused (exit 3).
  Verified by V-Q1.
- **Q2** A runner process (`ork loop runner`) SHALL drive every loop. It SHALL run as a systemd user service
  outside `admission.slice`, of `Type=notify` with `WatchdogSec=`, `Restart=on-failure` and `OnFailure=` a
  notify unit (`ork loop runner --units` prints both, with `PATH` and `XDG_RUNTIME_DIR` set). `ork loop
  runner --check` SHALL fail when user lingering is off. Verified by V-Q2.
- **Q3** Every unit SHALL write its stdout, stderr and exit code to files in its own directory under ork's
  state directory, so its result never depends on the runner being alive. On start the runner SHALL rebuild
  every loop from `ork.db` and these directories: a unit with an exit-code file is collected normally; one
  without whose scope unit is no longer active is `lost`, or `timeout` when systemd reports
  `Result=timeout`. A lost unit SHALL be re-run once (a round with a new session; a step is idempotent and
  detects work already done, e.g. a merge that happened); a second loss of the same unit SHALL park the
  loop. A unit younger than `loop.launch_grace_s` (default 15) is never marked lost. Verified by V-Q3, V-Q3b, V-Q3c.
- **Q4** Concurrency SHALL be capped by `loop.parallel` (an integer, or `none` for no cap, the default).
  Every unit ork started counts against it. Verified by V-Q4.
- **Q5** Before starting any unit except `post` steps, the runner SHALL pass admission (B2). `post` steps
  (dossier render, sync, forge writes, `notify.cmd`) are small, bounded by `loop.step_timeout_min`, and exempt
  from admission, `max_starts_per_tick` and `loop.parallel`, so notifications go out under memory pressure. A refused start SHALL wait and be
  retried; it SHALL NOT be dropped. Verified by V-Q5, V-Q5b.
- **Q6** `ork loop pause|resume|cancel <L>` and `ork loop drain` SHALL exist. Pause: no new unit of that loop
  starts; its running unit finishes. Resume: its next unit may start on the next tick. Drain: no queued loop
  starts; running loops continue to `done` or `parked`. Cancel: stops the loop's running unit, keeps its
  worktree and dossier, sets the attempt `kept` and the loop `cancelled`. Verified by V-Q6.
- **Q7** Every round SHALL be bounded by `loop.round_timeout_min` (default 45) and every step by
  `loop.step_timeout_min` (default 30) of wall time. A timed-out verify counts as a blocked round; a timed-out
  land or other step is retried once, then the loop is parked; a timed-out round is retried once, then the
  loop is parked. A loop waiting for admission, a provider or a merge longer than `notify.wait_hours`
  (default 2) SHALL notify once; a provider wait longer than `loop.provider_wait_max_h` (default 6) or a merge
  wait longer than `loop.merge_wait_max_h` (default 24) parks the loop. Verified by V-Q7.

- **Q8** An error while the runner handles one loop SHALL park that loop with the error (`loop-error`) and
  SHALL NOT stop the runner or other loops; transient errors (database busy, a `systemctl` call timing out) are
  retried for 3 ticks first. Verified by V-Q8.
- **Q9** A parked loop counts as live for Q1 and keeps its worktree and dossier. `ork loop resume <L>
  [--phase <p>] [--add-rounds <n>]` SHALL continue a parked loop: it re-enters the phase it parked in (or `p`,
  one of the phases the parked loop has already reached), raises `max_rounds` and `max_total_rounds` for this
  loop by `n` (default: enough for one more round), and the next round reads the user's `ork loop say` notes
  first. Only contract and green rounds may return `status: question`: their `questions[]` go to `## Open
  questions` and park the loop with reason `question` (one notification). A green `status: blocked` counts as
  a blocked round with the agent's reason in the dossier. Any other role returning `question` or `blocked` is
  an invalid result (L4). Verified by V-Q9.

### L. Loop phases

- **L1** A loop SHALL move through the phases `start, contract, red, green, verify, review, judge,
  acceptance, land, distill, done` only along the edges in design.md §3. ork SHALL refuse any other
  transition (exit 3). Verified by V-L1.
- **L2** Every round SHALL start a new agent session (new session id, new per-round config directory). ork
  SHALL NOT pass `--resume` or `--continue` to any agent. Each round's session id and transcript directory
  SHALL be kept until the dossier is archived so the user can open it later. Verified by V-L2.
- **L3** Each round's prompt SHALL be built by ork and contain exactly the sections listed for its role in
  design.md §5.1. No other instructions reach the agent: no conversation history, no user, project or local
  `CLAUDE.md`/`CLAUDE.local.md`, MCP servers, hooks or auto-memory (design.md §4). Verified by V-L3, V-L3b.
- **L4** Each round SHALL end with a structured result validated against that role's JSON schema
  (design.md §5.2). An invalid result SHALL be retried once with the validation error appended, unless the
  round was classified first as a policy refusal, provider limit, budget hit or missing sandbox (S3, B1). A
  second invalid result SHALL park the loop. Verified by V-L4.
- **L5** Contract round: the reviewer role SHALL turn the user's request (verbatim) and the brief into
  numbered criteria `K1..Kn`, each with how it will be proven (test, command, observable output, or manual)
  and whether its input domain can be generated (`generatable`), plus the dependency changes it needs. The
  contract is in the dossier before any code or test is written. Verified by V-L5.
- **L6** Default models: implementer `sonnet`; reviewer `opus` (contract, red, review, claim-verify);
  acceptance, judge and distill `opus`. All configurable (C1). Verified by V-C1.
- **L7** A loop SHALL be parked when E4 applies, when its total rounds reach `loop.max_total_rounds`
  (default 12; steps and rounds retried after `waiting:provider` do not count), or when its spend reaches
  `budget.loop_usd` (when set), regardless of the daily budget. Verified by V-L7, V-A3.
- **L8** Agents SHALL NOT commit. After red (tests and the manifest changes the contract names) and after
  green (all changes), a `commit` step SHALL commit the worktree, outside any sandbox, with git hooks and
  fsmonitor disabled for every ork git call on loop repos, and record each commit sha. Verify SHALL fail when
  any commit in base..HEAD is not a recorded ork commit. Before committing, the step SHALL scan the diff for
  the values of known credentials (the agent token, forge tokens) and secret patterns; a hit parks the loop.
  Verified by V-S4b, V-L8.

### T. Tests first and anti-gaming

- **T1** `loop.tdd` SHALL accept `auto | on | off`. `auto` SHALL mean on when `loop.suite_junit_cmd` is set and
  produces a JUnit report on the base during the start step (tests failing on the base are recorded as the
  baseline, not a reason to turn TDD off). With TDD on, red runs before green. Verified by V-T1.
- **T2** In the red round the reviewer role SHALL write visible tests in the worktree and hidden tests in the
  hidden store (design.md §6), never in the worktree or git. `loop.hidden_ratio` (default 0.3) sets the minimum
  share of criteria covered by at least one hidden test. Red runs with its own temp, cache and CLI temp
  directories (`CLAUDE_CODE_TMPDIR`), which no later round can read; after red, the commit step removes every
  untracked and ignored file in the worktree except `loop.setup_keep` paths and the CLI's per-worktree temp
  output, and fails red if any hidden-test marker (T11) remains in the worktree or the loop cache.
  Verified by V-T2, V-T2b.
- **T3** A `redcheck` step SHALL confirm that every new visible and hidden test fails on the base and names
  the criterion `K<i>` it proves; otherwise red fails. Verified by V-T3.
- **T4** Every criterion SHALL be covered by at least one test or by `proof: manual <how>` that acceptance
  checks; the redcheck step SHALL refuse to leave red otherwise. Verified by V-T4.
- **T5** The implementer SHALL NOT change protected files: `loop.test_globs`, files red created, and
  `loop.protected_globs` (design.md §13: test configs, `conftest.py`, build and dependency manifests and lock
  files, `setup.py`, `requirements*.txt`, `sitecustomize.py`, `usercustomize.py`, `*.pth`, `build.rs`,
  `Cargo.toml`, CI directories, `**/pytest.py`, `**/_pytest/**`, `**/unittest/**`, `CLAUDE.md`,
  `CLAUDE.local.md`, `AGENTS.md`, `.claude/**`). Verify SHALL fail on any green change that adds, edits,
  deletes or renames a protected file, or deletes or renames a test collected on the base. Dependency changes
  are contract items done in red. Verified by V-T5, V-T5b.
- **T6** No agent other than red, and no code the implementer wrote, SHALL be able to read the hidden store,
  ork's state directory, other loops' worktrees, any other round's Claude config or transcript directory, the
  memory root, credential files or the agent token, or reach the user's runtime sockets (systemd user manager,
  D-Bus, ssh-agent), through any tool or program. Reads are deny-by-default: a round may read only its
  worktree, its cache, its own config dir and the read-only toolchain paths; a step command sees only what its
  bubblewrap sandbox binds; the whole agent CLI process runs inside its own bubblewrap sandbox, so its file
  tools are confined too (design.md §7). Enforcement SHALL be at the OS level and fail closed. `ork loop
  runner --check` SHALL prove it with canary, credential, environment and socket probes for every role's
  settings and for a step, and SHALL exit non-zero and start no unit when any probe succeeds.
  Verified by V-T6, V-T6b, V-T6c.
- **T7** Verify SHALL run in a fresh trial worktree on disk inside the step sandbox: SETUP (network allowed;
  package cache only steps can reach, never a round's cache); a content hash of the installed environment;
  the suite via `loop.suite_junit_cmd` (no network, environment and sources bound read-only except the report,
  tmp and test cache paths); the content hash again; then the hidden tests copied in (same restrictions). Every run includes
  two ork-generated canary tests with random names, one that must fail and one that must pass. Verify SHALL
  pass only if both canaries have their expected outcome, every expected visible and hidden test id is present
  with outcome `passed` (skipped, xfail, error or missing fail), the collected count is at least the baseline
  plus the new tests, and the environment hash did not change. Otherwise it fails, as `tampered` for a wrong
  canary or a changed environment. Verified by V-T7, V-T7c, V-T5c.
- **T7b** Every round SHALL get its own fresh cache and temp directory, deleted when the round ends; no round
  can read another round's. Before every green round the commit step's marker scan (T2) SHALL run on the
  worktree again. Verified by V-T2b.
- **T8** When `loop.mutation.cmd` is set, verify SHALL run it last, after the hidden run, in its own fresh
  trial worktree (visible tests only, step sandbox), and fail below `loop.mutation.min_score`. When it is unset, `runner --check` warns and `ork loops` marks the loop
  `mutation:off`. Verified by V-T8.
- **T9** With TDD off, the review result SHALL include `coverage[{criterion, test_id | manual}]` for every
  criterion; ork SHALL reject the result (L4) when a criterion is missing or a test id is absent from the
  verify report. Verified by V-T9.
- **T10** With `loop.property_tests` `on`, or `auto` (default) when `loop.property_lib` is importable in the
  job's environment, red SHALL write at least one `kind: property` test for every `generatable` criterion; the
  redcheck step refuses to leave red otherwise. Verified by V-T10.
- **T11** No hidden-test information SHALL reach a green round, the dossier or a claim: green learns only
  "N hidden tests failed for criteria K…". ork SHALL scan every agent text that can reach green, the dossier or
  a forge (review findings except checklist item 5, acceptance evidence, judge reasons, `notes[]`, `claims[]`)
  for hidden-test source lines (normalized, ≥ 12 chars), hidden test ids and hidden file paths, and reject the
  result (review, acceptance, judge: invalid, L4) or drop the entry with an event. Verified by V-T11.
- **T12** Verify SHALL fail as `tampered` when a changed non-test file imports a test framework, patches
  `builtins`, or uses runtime introspection to reach other code (`sys._getframe`, `inspect`, `sys.settrace`,
  `sys.setprofile`, `gc.get_referrers`, `f_locals`, `tb_frame`), unless a contract criterion names that file. Residual risk, stated on purpose: code that recognises the canaries and fakes only the other
  outcomes is caught only by review (design.md §8 item 8); so is code that opens the hidden test files copied
  into the trial during the hidden run (design.md §8 item 9). Verified by V-T5c.

### R. Review

- **R1** Every green that passed verify SHALL get a review round by a fresh reviewer session. Verified by V-R1.
- **R2** The reviewer SHALL get what design.md §5.1 lists for `review`, including the anti-gaming checklist
  (design.md §8). Findings carry `blocks`, proof, and the criterion or rule broken. Verified by V-L3, V-L4.
- **R3** A blocker's proof SHALL be checkable: a `path:line` with a `quote` that ork finds on that line, or a
  command that a `proofs` step re-runs in the step sandbox (read-only) with the claimed result. A `blocks:
  yes` finding whose proof does not check SHALL be downgraded to a follow-up and counted as dismissed.
  Verified by V-R3.
- **R4** Blocked: the blockers (T11-filtered) SHALL be written verbatim to the dossier and the loop returns to
  green, which reads them from the dossier. Verified by V-R4.
- **R5** When a blocked round brings the count to or past `loop.max_rounds` (default 3), the loop SHALL go to
  a judge round if open blockers exist, else E4 applies. Verified by V-E1, V-A3.
- **R6** Follow-ups SHALL be recorded as notes (existing `ork note … followup`) with the loop id as source.
  Verified by V-R6.
- **R7** Rounds of read-only roles (contract, review, acceptance, judge, claim-verify, distill) SHALL leave the
  worktree unchanged; ork checks `git status --porcelain` after each and parks the loop on a change.
  Verified by V-S4.

### A. Acceptance

- **A1** After a passing review, an acceptance round SHALL run with a fresh session that receives only the
  `acceptance` column of design.md §5.1: user notes, the request verbatim, the contract, per-criterion test
  outcomes (hidden ones aggregated per criterion), the output of the contract's commands (run by a `proofs`
  step), and the list of changed files with no diff. Not the brief, any review, the dossier's Rounds or green
  reports. Verified by V-A1, V-L3.
- **A2** Its result states `met | not met | cannot tell` per criterion and, as `request_met`, for the request
  as a whole, with evidence. A request-level `not met` blocks even when every criterion is `met`. Any
  `not met` counts as a blocked round and returns to green with the (T11-filtered) finding in the dossier;
  `cannot tell` parks the loop and asks the user. Verified by V-A2, V-A3.
- **A3** `loop.acceptance` SHALL accept `on | off` (default `on`). With `off`, review pass goes to land.
  Verified by V-A4.

Rationale for A vs R: the reviewer judges the code against the contract and shares any misunderstanding baked
into the contract. Acceptance sees the request and the outcome but not the reasoning, so it can catch a
contract that drifted from what the user asked.

### E. Escalation and judge

- **E1** When blocked rounds reach `loop.escalate_after` (default 2), later green rounds SHALL use
  `loop.escalate_model` (default `opus`). Verified by V-E1.
- **E2** A green result MAY dispute open blockers (`disputes[{finding_id, evidence}]`). ork then commits the
  round's changes and runs a judge round on the disputed findings before verify (design.md §3).
  Verified by V-E2.
- **E3** The judge is a fresh session of `loop.judge.model` receiving only the `judge` column of design.md
  §5.1. Each ruling (`upheld | overruled`, reason) is final for that finding within the loop; overruled
  findings become dismissed. After the judge: no open blocker → verify; otherwise → green, or parked if E4
  applies. A judge that overruled everything at `max_rounds` gives the loop no further judge: the next blocked
  round parks it. A judge round adds no blocked round. Verified by V-E2, V-E3.
- **E4** The loop SHALL be parked and the user asked (one notification) when blocked rounds reach or exceed
  `loop.max_rounds` and either the judge upholds a blocker or no open blocker exists (only verify or
  acceptance failures). Verified by V-E3, V-A3.

### M. Persistent memory (dossier)

- **M1** `memory.root` and `memory.project.<repo path>` SHALL locate a project's memory directory; ork writes
  only below `<project memory dir>/ork/`. With `memory.root` set but no mapping for the repo, the directory is
  `<memory.root>/ork-unmapped/<repo name>/ork/` and `runner --check` warns; with no `memory.root`,
  `~/.local/share/orkestra/memory/<repo name>/ork/`. Verified by V-M1.
- **M2** Each loop has one dossier `ork/tasks/<job> T<n> <title>.md`: a title line, a `State:` line, then the
  headings `## Request`, `## Contract`, `## Decisions`, `## Rounds`, `## Ruled out`, `## Open questions`,
  `## Claims`, `## Follow-ups`, in this order. Verified by V-M2.
- **M3** Dossier content SHALL be entries in `ork.db` (source of truth), rendered to the file after every
  write. Agents add entries only through their round result, only to the sections design.md §9 allows for
  their role, rendered as quoted data with an author tag. Entries are append-only; corrections name the entry
  they replace. Verified by V-M3.
- **M4** Before rendering, ork SHALL compare the file's hash with the last render. An outside edit is kept as
  `<name>.edited-<ts>.md`, imported as an `external` entry that no prompt includes until the user confirms it
  with `ork loop say`, and the file is re-rendered. Verified by V-M4.
- **M5** Every prompt SHALL stay within `loop.context_budget` tokens (default 60k, chars/3.5). Trimming order:
  older Rounds to one-line ork-generated summaries; then a diff larger than its share becomes `git diff
  --stat` plus the file list and an instruction to read the diff in the worktree; then command outputs keep
  head and tail with a marker. A brief alone above half the budget SHALL be refused at enqueue (exit 3). No LLM
  summarizes for ork. Verified by V-M5, V-M5b.
- **M6** A compaction reported by the PreCompact hook SHALL be recorded on the round. Verified by V-M6.
- **M7** On land, a distill round proposes entries for `ork/lessons.md` and `ork/reviewer.md`. ork appends them
  under `## Proposed` with the loop id, under a per-project file lock; prompts include only accepted entries.
  `ork memory accept|reject <id>` moves them; `memory.auto_accept=on` auto-accepts lessons entries only,
  never reviewer entries. Files stay under `memory.max_lines` (default 200); overflow and the dossier move to
  `ork/archive/`. Human lines are kept byte-for-byte. ork never writes the project's rules file.
  Verified by V-M7.
- **M8** Contract, red, green, review and distill rounds receive accepted `lessons.md` entries; contract, red,
  review and distill also accepted `reviewer.md` entries. Acceptance, judge and claim-verify receive neither.
  Verified by V-L3.
- **M9** Every dossier write SHALL be followed by `memory.sync_cmd` when set, run one at a time across loops
  (requests merged while one runs); a failing sync is recorded and retried on the next write and never blocks
  a loop. Verified by V-M9.

### I. Claims: issues and tasks

- **I1** Any round's result MAY contain claims `{kind: issue|task, target: project|orkestra, title, body,
  evidence}`, stored as `proposed` (after the T11 scan) and listed in the dossier. A `target: orkestra` claim
  when `loop.self_repo` is unset is stored as `refused` with that reason. Verified by V-I1.
- **I2** An issue claim SHALL be filed only after a claim-verify round returns `confirmed`. The claim-verify
  round has no network; ork fetches the target's open-issue search results, its visibility and the files the
  evidence cites and passes them in. Claim-verify rounds are side rounds: they do not change the loop's phase,
  count against `loop.parallel` and the budget, and do not start after the daily budget stop.
  Verified by V-I2.
- **I3** Before filing, ork SHALL search open issues in the target repo; a likely duplicate gets a comment
  with the loop id instead of a new issue. Verified by V-I3.
- **I4** Filed issues carry label `ork-found` (created idempotently if missing) and the loop id, on the target repo's forge (GitHub via `gh`,
  Gitea via its API); `target: orkestra` files on `loop.self_repo`. No issue or comment from a loop is posted
  before the loop is done, parked or cancelled. A failed forge write is retried with exponential backoff
  (from 1 min, at most 5 tries) and then marked `failed` with one notification; it never blocks other work.
  Verified by V-I4, V-I4b.
- **I5** A task claim SHALL create a task row in state `proposed` (same job, or `loop.self_job` for orkestra)
  at once; `ork ready` and dispatch skip `proposed` tasks. It is queued (task state `queued`, loop queue row)
  only after `ork claim approve <id>`, which requires a brief with EDIT/CREATE lines and an ACCEPT (given with
  `--brief`/`--accept` or set before by `ork task-set`), or a `loop.auto_approve` rule that names a brief
  template; capped by `loop.max_auto_tasks_per_day` (default 5). Verified by V-I5.
- **I6** Claims per loop are capped by `loop.claim_budget` (default 5; extra ones `over-budget`, not
  verified); a loop started from a claimed task has depth +1, and claims above `loop.claim_depth` (default 2)
  are refused. Verified by V-I6.
- **I7** Before posting any issue or comment, ork SHALL redact absolute paths, the memory root, STATE, HIDDEN,
  secret-pattern matches, and any normalized line (≥ 12 chars) of user notes, the request or memory-store
  text. Every issue or comment for a public target repo SHALL wait in `confirmed-pending` until `ork claim
  approve`, which shows the redacted text. Verified by V-I7, V-I7b.

### C. Configuration

- **C1** Every key in design.md §13 SHALL be settable at the levels the table allows, later winning: profile
  (`ork config-set <key> <value>`), job (`ork plan-set <job> --loop k=v`), task (`ork task-set <job> <n>
  --loop k=v`, with the state argument optional when `--loop` is given), start (`ork loop start … --set k=v`).
  `ork loop config <L>` prints each effective value and its level. Verified by V-C1.
- **C2** An unknown key SHALL be a usage error (exit 2, as `config-set` does today) listing valid keys; a known
  key at a level the table does not allow SHALL be refused (exit 3). Verified by V-C1, V-C2.
- **C3** A loop's effective configuration is frozen at start, except keys marked `live` in design.md §13.
  Verified by V-C3.

### B. Budget and resources

- **B1** `budget.daily_usd` and `budget.daily_tokens` (default unset) and `budget.loop_usd` (default 20): when
  a daily limit is reached, no new loop and no claim-verify round starts (`budget.loop_usd` is a separate
  per-loop cap that parks a running loop; set it to `unset` to disable); units of started loops continue, bounded by L7. Spend comes from each agent
  run's reported usage; a lost or timed-out round without a report is charged `budget.round_usd`. A provider
  usage or rate limit puts the loop in `waiting:provider` (retry with backoff 1, 2, 4 … up to 60 min; not
  parked; L7 and Q7 bound it), and no new loop starts while any loop waits so. A round stopped by
  `--max-budget-usd` is retried once with a fresh session; a second hit parks the loop. Verified by V-B1, V-B1b.
- **B2** Admission before any unit: refuse when `MemAvailable` minus a reserve for units started in the last
  `admission.settle_s` (default 30 s; the reserve per unit is the last measured peak of its kind and role in
  this repo, written by the unit's wrapper from its own cgroup `memory.peak`; a step's peak is the maximum of
  its own and every command scope it ran; default `admission.reserve_gb` 1.5) is below `admission.min_mem_gb` (default 6), or `/proc/pressure/memory` some
  avg10 > `admission.max_psi` (default 10), or free disk on the state directory's filesystem is below
  `admission.min_disk_gb` (default 20). At most `admission.max_starts_per_tick` (default 1) units start per
  tick. Measurements only. Verified by V-B2, V-Q5b.
- **B3** Every round and every step command SHALL run in a systemd user scope under `admission.slice`
  (default `ork.slice`) with `ulimit -c 0`, a `RuntimeMaxSec` per Q7, an explicit environment (nothing
  inherited from the runner), and `TMPDIR` and caches on disk: rounds under `~/.cache/orkestra/agent/L<id>/`
  (red: under its own hidden directory), step commands under `STATE/pkgcache/<repo>/`. Step supervisors run in
  `orksteps.slice` (a sibling, no dash). The runner SHALL set `ork.slice` `MemoryMax` to
  `admission.slice_max` (default 60% of RAM) and `MemoryHigh` to 90% of that. Verified by V-B3, V-B3b.
- **B4** Trial worktrees SHALL be created under ork's state directory on disk, never under `$TMPDIR` or
  `/tmp`, for every caller of the trial-worktree helper, and leftovers removed when the runner starts.
  Verified by V-B4.

### O. Observability and the user

- **O1** `ork loops` lists every loop (id, task, phase, state, rounds, models, elapsed, spend, last event,
  `mutation:off` and `tdd:off` when applicable) and the count of unmanaged `claude` processes; `ork loop show <L>` shows
  units, verdicts, session ids, spend, dossier path, claims and effective config. Both accept `--json`
  (design.md §12). Verified by V-O1.
- **O2** Every event kind in design.md §11 SHALL be written when it happens. Verified by V-O2.
- **O3** `notify.cmd` is called only for: a parked loop, a question, a landed loop, a budget or provider stop,
  a claim or memory entry waiting for approval, a wait longer than `notify.wait_hours`, and a runner failure
  (by the `OnFailure=` unit). At most one per loop per phase. Verified by V-O3.
- **O4** `ork loop say <L> '<text>'` adds a user entry that the next round whose role takes user notes
  (design.md §5.1) reads first. Verified by V-O4.

### S. Safety and integrity

- **S1** A loop lands only through ork's land path (verified head, trial merge, suite) after review pass and
  acceptance pass (or acceptance off); the attempt becomes `approved` only then. A land that ends with the PR
  open or waiting for CI puts the loop in `waiting:merge`; the land step is re-run each tick until the PR is
  merged (then distill). The land step polls the PR cheaply and runs a new trial merge only when the PR head,
  the base sha or the gate state changed; re-runs back off exponentially up to 15 minutes. A merge conflict, a
  failing suite, failed CI, `loop.merge_wait_max_h`, 5 identical unclassified merge refusals, or Q7 parks it.
  Verified by V-S1, V-S1b, V-S1c.
- **S2** No agent can approve, merge, change config, file an issue or add a user note. Results carry no
  authority fields. Each round's environment carries `ORK_ROUND=<token>` and `ORK_ROUND_STATE=<state dir>`;
  ork SHALL refuse (exit 3) every mutating command whose resolved state dir equals `ORK_ROUND_STATE`, except
  `ork loop event <unit> compacted` with the matching token. Commands against another state dir (for example
  orkestra's own test suite) are not affected. Verified by V-S2, V-S2b.
- **S3** A round stopped by a provider safety or policy refusal, or one whose sandbox did not start, SHALL be
  classified from the CLI's result fields before L4, and the loop parked; ork SHALL NOT retry, rephrase or
  switch models. Verified by V-S3.
- **S4** Agents can write only inside their loop worktree (excluding `.git`, `.claude/`, `CLAUDE.local.md`,
  `.mcp.json`) and their cache dir; red also its hidden dir; read-only roles nowhere in the repo (R7). Rounds
  never read settings, instructions or MCP config from the worktree (design.md §4). Enforced at the OS level. Before every ork git
  call ork checks the worktree's `.git` pointer, and before and after each round it hashes the repo's hooks
  directory and the code-executing git config keys (`core.*`, `include*`, `filter.*`, `diff.*`, `merge.*`); a
  change parks the loop. Verified by V-S4, V-S4b.
- **S5** `ork.db` uses WAL with ork's existing 60 s busy timeout; the runner takes a daily `.backup` and runs
  `PRAGMA integrity_check` on start, refusing to start on failure. Verified by V-S5.
- **S6** Agent rounds have no network except the model API reached by the CLI process (no WebFetch or
  WebSearch); step commands have none except SETUP, which may reach package registries. Verified by V-T6, V-S6.

## 6. Open decisions for the user

- **OD1** Dossier rendering into the vault on every write (live in Obsidian, more sync commits) or only at
  phase changes. Spec assumes every write.
- **OD2** Judge model: a fresh Opus session (default) or another family via `loop.judge.cmd`.
- **OD3** The author's vault `AGENTS.md` forbids work logs; the `ork/` subtree needs an explicit exception.
- **OD4** Runner-started agents are headless and do not appear as T3 threads; the user inspects them with `ork
  loop show` and `CLAUDE_CONFIG_DIR=<SESS>/L<id>/u<seq> claude --resume <session id>`.
- **OD5** `memory.auto_accept` default `off`. Reviewer entries always need approval.
- **OD6** Agent authentication uses a long-lived token from `claude setup-token` stored in
  `loop.auth_token_file` (inside a directory every round denies), so rounds never copy or refresh the user's
  interactive login.
- **OD8** `loop.max_rounds` default 3 differs from the recorded orkestra rule of at most 2 review rounds per
  attempt; the user confirms which default loops use.
- **OD7** Trust boundaries the user accepts by configuration: `memory.auto_accept=on` lets distilled agent text
  reach later prompts without review; `loop.auto_approve` lets an agent-written claim become a new loop's
  request.
