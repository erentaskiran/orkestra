"""The code of ork. Standard library only. cli/ork.py starts cli; no module here imports ork.

New code goes into the module whose line below names its job. No line fits: a new module in the folder that owns the
job, with its line here. No module has a protected name such as setup, which no loop could change (loop.protected_globs).
cli/tests/repo/test_map.py keeps the map, the names, the sizes and the imports.

The folders. guards, state and forge import only each other; the rest may use everything but cli:

guards/: pure judgements on a diff, a test report or a test file; no database, no git writes
state/: ork.db, the environment, the settings; not what a job, attempt or loop means
forge/: talks to GitHub and Gitea; does not decide whether a merge is allowed
attempt/: one try at a task, by hand or by a loop, from worktree to merge and cleanup; not the loop's steps
round/: one run of the model: prompt, sandboxed settings, launch, result; not what happens between rounds
loop/: the life of a loop between units: queue, phases, tick, waits, places, outbox; not the work of a step
sandbox/: what a unit may reach, and the probes that check it; not what a role is told
plan/: jobs, tasks, decisions, promises, runs and the texts that show them; not running a task
brief/: the text of a task: fields, checks, dispatch; not the state of the task
step/: the work ork does between rounds, one module per step kind; not when a step may start
claims/: issues and tasks that rounds propose; not the forge calls of a merge

The modules:

cli: the ork command: parser order, the round guard, exit codes
attempt/clean: removes worktrees and branches that are safe to remove (ork clean, cleanup)
attempt/create: a new attempt and its worktree (ork attempt-new, attempt-set, attempt-show)
attempt/gate: the last look before a merge: every fact that decides it, read again
attempt/landing: ork land: trial, then PR and merge, Gitea merge or local merge
attempt/mergeproof: the promise proofs owed at a merge commit
attempt/preflight: ork preflight: identity, access, SETUP and SUITE on the base before a job's first attempt
attempt/prepare: fresh worktrees, the job's SETUP, commands with a time limit, and programs that a loop would not find
attempt/proofs: the proofs of an attempt run by hand: at the base and at the head
attempt/review: ork review: the rounds of a hand review and their limit
attempt/settle: reads the PR of an attempt and moves the attempt (ork reconcile)
attempt/states: the attempt states, the moves between them, unverify, unapprove
attempt/tree: git facts of a checkout: snapshot, dirty parent, ready for a local merge, fresh base, changed lines, merge count
attempt/trial: the trial merge on the newest base and its gate
attempt/verify: ork verify: clean tree, scope, ACCEPT, SUITE, proofs
brief/dispatch: ork dispatch: the text a worker starts with
brief/impact: test files outside a brief's scope that pin what it changes
brief/lint: ork brief-check and its rules for ACCEPT, SUITE and denied commands
brief/render: the result of a brief round: its rules beyond the schema and the brief text ork writes from it
claims/claimflow: claims of rounds: record, verify, post as issue, queue as task (ork claim)
claims/claims: the claim states, admission, redaction, duplicate matching; no I/O
forge/gh_login: ork gh-login: logs gh in to github.com without a terminal and sets git up for it
forge/gitea: Gitea: credentials, HTTP, the gates of a pull request, the git credential helper
forge/gitea_pr: ork pr: statuses and reviews of a Gitea pull request
forge/issue_claim: the claim of an issue at origin, the ref refs/ork/issues/<n>: take, read, free
forge/issues: GitHub issues through gh: one issue, a new one, all open ones of the login, the login of gh, the open pull requests that close it, the visibility of the repository
forge/pull: GitHub pull requests through gh: checks and merge
guards/gaming: what a diff may not do: conflict markers, tripwires, skips, suppressions
guards/guards: the pure checks: JUnit outcomes, hidden-test markers, protected globs, secrets, tripwires
guards/pieces: the hunks of a merged change as pieces of code: comment lines, line numbers, the undo (ork loose)
guards/proof: what a proof run showed, the PROOF lines of a brief, the records of a proof
guards/t12: the scan for tests that read the hidden tests or the test environment
loop/admission: memory, disk, CPU slice and budget: whether a unit may start; no loop state
loop/allow: the files and single changes a person allowed one loop beside its brief: their checks and what rounds are told
loop/alive: when the runner was alive: the mark of each tick and the host gaps
loop/answer: reads the owner's answer to the question of a brief round from the issue and resumes the loop
loop/backup: the daily copy of ork.db
loop/byhand: ork heavy: a command of a person or an agent session waits for a place, runs and gives it back
loop/comment: the comments that ork writes on the issue of a loop: queued as outbox rows, written by the post step
loop/control: ork loop resume, answer, cancel and drain
loop/endcommand: ork loop end-command: ends only the command that the agent of the running round waits for
loop/heavy: which heavy step gets the next place
loop/issue: the stored text of the GitHub issue a task was made from, and the command that makes such a task (ork issue)
loop/issue_end: frees the claim of an issue once its loop is done or cancelled, and tries again while origin refuses
loop/issue_new: opens an issue with a text on stdin and takes it into the queue (ork issue --new)
loop/issue_watch: takes new issues of a repository into the queue by itself while that is on (ork issue watch)
loop/loose: ork loose, and the start, giving way and collecting of the runner's trial
loop/listing: what a loop looks like from outside (ork loops, ork loop show) and its paths
loop/live: the events of the rounds and steps of loops, through ork-read (ork watch, ork replay)
loop/livereader: the ork-read of this checkout, its rules and start, and the session files that it gets
loop/needs: what this machine still lacks before the first loop, as one line of JSON, read only (ork setup)
loop/notify: notifications: their text, the calls of notify.cmd, notes about failed tries
loop/phase: the phase machine: event to next phase; pure
loop/outcome: what a loop came to: its failing tests, why it ended, where its findings stand (ork snapshot)
loop/places: the places for heavy steps: who holds one, who waits
loop/post: the outbox and its post steps: dossier, memory (ork loop say, event, ork memory)
loop/provider: provider limits with a reset time
loop/queue: the loop queue: create, entry gate, enqueue, pause
loop/recheck: which built promise the runner checks next: starts and collects its unit
loop/resume: which parks resume by themselves, and how often
loop/result: what one loop changed and what proves it, as one line of JSON, read only (ork result, ork diff)
loop/service: the runner service and its systemd user units (ork loop runner)
loop/service_switch: turns the runner service on, after a passed sandbox check, and off (ork service)
loop/snapshot: what a program shows of the loops, as one line of JSON, read only (ork snapshot)
loop/start: what may start now: due units, memory measure, admission (the command ork loop start is in loop/tick)
loop/postfolders: removes the folder of an ended post step some days after its end
loop/stops: the limits of a loop and what its stop wants, as data and as a command (ork snapshot), read only
loop/store: the loop row and its frozen config: read, apply an event, park; unit clock
loop/systemd: systemctl calls and the state of a unit's scope
loop/timeline: the spans of one loop, its stages and what it waited for between them; pure (ork snapshot)
loop/versions: ork install: a package's ork as one folder per version in the user's folder, and the runner's change to it
loop/takeback: takes back the auto-merge or merge queue entry that ork left on GitHub for an attempt that is not approved any more or whose loop parked because the work may not be merged
loop/tick: one runner tick and its guards (ork loop start)
loop/waits: how long a loop waits for a merge, a provider, admission or the budget
plan/close: the end of a job: ork close, discard, followups
plan/jobs: ork plan-new, plan-set, plan-move, plans
plan/notes: decisions, notes and programs
plan/recheck: whether built promises still hold at the newest base (ork spec recheck)
plan/runs: mode runs: ork run-start, run-note, run-show, run-end
plan/show: ork plan-show: the whole plan as Markdown
plan/spec: promises: ork spec, covers of a task, what is built and what is owed
plan/status: ork status and ork log
plan/tasks: ork task-add, task-set, ready, uses
plan/watch: ork watchdog and ork handoff
round/agent_token: ork token: the agent token from stdin, its trial with Claude and its file
round/asked: the questions of a result and the answers that a round gives for them
round/collect: what a finished round gave: classify, usage, contract, next unit
round/dirs: where a round's files are: unit names, hidden tests, cache, temp, masked paths
round/dossier: the rendered dossier and the memory files
round/inputs: what a round is told about the loop, and what its result writes to the dossier
round/launch: starts a round: agent files, token, wrapper, claude command line
round/prompt: round prompts, the schemas and the validation of a round's result
round/settings: the Claude Code settings of a round: denied commands, writable paths
sandbox/check: ork loop runner --check: runs the probes, keeps the result, the gate
sandbox/check_probe: the program that probes the kernel layer inside a round sandbox
sandbox/isolation: bwrap arguments of steps and rounds, git hardening
sandbox/probe: the probes of the round and step sandboxes
state/briefs: the paths and keys of a brief: EDIT, CREATE, scope, hash, file
state/config: the loop config keys, their levels and checks (ork loop config)
state/core: errors, ORK_* environment, clock, commands, git, locks, rows, events
state/integrity: damage of ork.db: integrity check and full read
state/profile: the profile: ork config-set, config-show
state/schema: the tables of ork.db
step/after: what follows a step that ended
step/briefing: the brief round's tests: which files ork commits, the clean-up, the brief for the runner
step/commit: the commit step, and the collect that step/proofrun builds on
step/failure: the excerpt of a failed test run that a green round gets
step/kinds: the table of step kinds and ork loop step
step/land: the land step
step/loose: the trial of ork loose: the merged change, its pieces and the test runs
step/mergerecord: the record of what a loop's merged pull request changed: commits, files, diff, checks
step/mutation: hidden runs, mutation score, canaries, leak filter
step/proofrun: promise proofs in the loop, the proofs step, quote checks, and the collect step (its step_collect is the one in step/kinds)
step/pullrequest: a loop's GitHub pull request: checks, reruns, missing checks
step/quick: the quick check: loop.quick_check, a project's linter, before ACCEPT and the suite, and what green is told of it
step/recheck: the recheck step: checks one built promise at the newest base
step/redphase: the red round's tests: staging, setup step, redcheck step
step/start: the start step and the trial worktree
step/steps: launches a step unit and finds the next due step
step/sync: the sync step
step/trial: the trial step
step/verify: the verify step
"""
