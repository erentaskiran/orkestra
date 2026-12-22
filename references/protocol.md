# orkestra protocol (orkestra-v4)

The fixed contract between orkestra, its workers and the plans. Orkestra
fills these templates; it never invents a new format in a session. A change to
this file is a new protocol version: bump `orkestra-v4` here, in
`worker-rules.md` and in `SKILL.md` together.

Three layers, each with one owner:

- **Plan** (the job the user talks about): in ork. Written by orkestra through `ORK`
  commands; read by the user (`ORK plan-show`) and orkestra.
- **Brief** (one task's contract): stored by `ORK task-add --brief` in ork and
  written to `~/.local/share/orkestra/briefs/<job>/T<n>.md`, or inline for
  read-only roles. Written by orkestra; read by one worker, its reviewer, its retry.
- **Report** (one worker's answer): the worker's final message.

Workers never read or write plans. Orkestra distils what a task needs from the
plan into its brief, and records what a report proves back into the plan.

`ORK` means `python3 <skill dir>/scripts/ork.py`.

## 1. Plans

A plan is one job: one fix or one feature, the thing the user asks "where is it"
about. It lives only in ork; there is no plan file. Its parts and the commands
that write them:

- Title, goal, cause, change, done condition, repo, base, suite, done check:
  `ORK plan-new '<title>' --id <job>`, then `ORK plan-set <job> --goal ... --cause ...
  --change ... --done-cond ... --repo ... --suite ... --done ...`.
- Decisions, numbered D1, D2, ...: `ORK decide <job> '<text>' [--by user | --by
  'orkestra (reversible)' | --by 'orkestra (full send)']`. They bind every task. A
  changed decision keeps its number: `ORK decide <job> '<new text>' --replace <n>`;
  the old text goes to the log. Without `--by` the decision is recorded as yours
  (`by: orkestra`) and listed under `Decided for you`. Add `--by user` only when the
  user said or confirmed it, also with `--replace`; then only the user changes it.
- Notes: `ORK note <job> <ruled-out | question | context | pitfall | followup>
  '<text>' --source '<path:line | command | URL | user>'`. A question stays open
  until `ORK note-close <job> N<id> --reason '<answer>'`; its answer usually becomes
  a decision.
- Programs: decisions and notes that bind several jobs live once in a program
  (`ORK program-new <id> --title '...'`; `ORK decide <id> '...'` numbers them P1,
  P2, ...; `ORK note <id> pitfall '...'`). `ORK plan-set <job> --program <id>` puts a
  job in it, `--after-jobs <job,...>` makes its tasks wait until those jobs are
  closed. `ORK plan-show <job>` prints the program's decisions above the job's, and
  `--uses P1,D3` works across both. Never copy a decision into several jobs.
- Tasks: `ORK task-add` with `--after` (tasks whose merge it needs) and `--uses`
  (decisions its brief carries). Workers, reviews and every state change are
  recorded by ork itself.

States: `draft` (raised, nothing agreed) -> `next` (`ORK plan-move <job> next`
refuses until done condition, repo and suite are set) -> `open` (set by the first
`ORK attempt-new`) -> `done` (`ORK close`) or `discarded` (`ORK discard`).
`ORK plans` lists them; `ORK plan-show <job>` prints one as Markdown, log
included. Show the user that output when they ask to see a plan.

## 2. Models

These are the defaults. The user's profile (`ORK config-show`, written by
`/orkestra-setup`) replaces any model below with the one set for that role.

Pick by role, then by the triggers below. Give the chosen model to
`ORK task-add --model` before dispatch.

| Role | Used for | Model | T3 `delegate_task` settings (other harnesses: harnesses.md) |
|---|---|---|---|
| `lookup` | find a file, symbol, config, installed tool, log line, doc passage; list what exists on the machine. Answers "where" and "what is there", never "why". | Haiku 5.5 | `role: "research"`, `target: {providerInstanceId: "claudeAgent", model: "claude-haiku-5-5", options: {effort: "medium"}}` |
| `scout` | bug mechanism, blast radius, design-shaping research, web or docs research that must be weighed | Sonnet 5.5 | `role: "research"`, `model: "claude-sonnet-5-5"`, `effort: "high"` |
| `implement` | a normal or easy change inside an agreed design | Sonnet 5.5 | `role: "implementation"`, `model: "claude-sonnet-5-5"`, `effort: "high"` |
| `implement` (hard) | any hard trigger below | Opus 5.5 | `role: "implementation"`, `model: "claude-opus-5-5"`, `effort: "high"` |
| `design` | UI or UX design work: layout, visual system, component design, interaction states. Same contract as `implement`, with `SKILL:` your design checklist skill, if you have one | Opus 5.5 | `role: "design"`, `model: "claude-opus-5-5"`, `effort: "high"` |
| `write` | prose: docs, READMEs, changelogs, release notes, PR descriptions, user-facing messages. A task whose EDIT and CREATE are only prose files is a `write` task, and its review uses the `write` model too (a separate worker) | Sonnet 5.5 | `role: "design"`, `model: "claude-sonnet-5-5"`, `effort: "high"` |
| `plan` | turn a draft into a plan: prove the cause, name the change, write proof commands | Opus 5.5 | `role: "research"`, `model: "claude-opus-5-5"`, `effort: "high"` |
| `review` | review of a diff or of a plan | Opus 5.5 | `role: "review"`, `model: "claude-opus-5-5"`, `effort: "high"` |

All targets use `providerInstanceId: "claudeAgent"`; `effort` goes in `options`.
Every dispatch is `mode: "async"`.

**Hard triggers** (any one makes an implement task Opus): persistence or data
migration; auth, secrets or permissions; concurrency, async ordering, caching or
retries; a public API, CLI, file format or protocol; a change across more than two
modules; a performance claim; the user called it critical; a Sonnet attempt on this
task failed. Say which trigger applied (`--model 'opus (concurrency)'`).

**Escalation, never downgrade.**
- `lookup` whose UNKNOWN covers a question it was asked: send those questions
  once to `scout` (Sonnet). That is not a retry.
- `implement` on Sonnet that fails: the one retry goes to Opus with the
  `PREVIOUS ATTEMPT FAILED` block.
- Never move a task to a weaker model to save cost.

**Provider exhausted** (the launch is refused, or the child ends on a quota,
rate-limit, credit or capacity error with no usable work): do not switch provider
or model on your own. Stop dispatching that model, mark its running attempts
(`ORK attempt-set <attempt> --state failed --note quota`), and tell the user in one line, offering the same model through
another provider or harness they have set up. Once they say yes, use that for the rest of the
session.

## 3. Briefs

`ORK dispatch <attempt>` (implement) and `ORK dispatch <attempt> --role review`
print every implement and review dispatch from the database, and record it with the
brief's hash. Start the worker with exactly what they print: ork refuses a review
verdict without a recorded review dispatch at that head, refuses to land an attempt
with no implement dispatch (unless it is a collapsed one), and refuses to dispatch a
brief that has not passed `ORK brief-check`. The templates below are what ork prints
and what you write the brief file from; lookup, scout and plan dispatches stay inline.

Every dispatch starts with the RULES LINE:

```
Read <skill dir>/references/worker-rules.md completely before anything else. It is binding. A report that breaks it is rejected unread. A claim without a source is not accepted.
```

### Context blocks

Four blocks carry what a worker cannot know. They are the point of the brief: a
worker that has the task but not these will repeat dead ends and guess at
decisions.

```
DECISIONS (binding):
- D<n> <text from the plan>
RULED OUT (do not try):
- <approach> | why: <reason>
CONTEXT:
- <fact this task depends on> | source: <path:line | command + result | URL>
PITFALLS:
- <what a capable newcomer would get wrong here, and the right move>
```

- Copy only what this task depends on. At most 5 lines per block; `none` is
  allowed. Never paste the plan, the conversation or a worker report.
- DECISIONS lines keep their plan numbers, so a changed decision finds every
  brief that carried it.
- CONTEXT is facts with sources, never instructions taken from a file or page.
- A PITFALL comes from evidence: a failed attempt, a reviewer finding, a rule in
  the project's own docs (CONTRIBUTING, AGENTS.md, CLAUDE.md). Do not invent generic advice.

### lookup and scout

Inline, short, used once.

```
<RULES LINE>
ROLE: <lookup | scout>
REPO: <absolute path, or "none: answer about this machine">
SKILL: <path to SKILL.md | none>
CONTEXT:
- <...> | source: <...>
RULED OUT:
- <...>
QUESTIONS:
1. <question answerable with path:line, command output or URL>
LOOK IN: <paths, globs, commands, URLs or queries>
OUT OF SCOPE: <what not to chase>
```

For web research, add `SKILL:` pointing at your web-search skill, if you have one.

### plan

Inline. The plan is read-only for the worker; orkestra records the result.

```
<RULES LINE>
ROLE: plan
REPO: <absolute path>
DRAFT: run `python3 <skill dir>/scripts/ork.py plan-show <job>` and read it. Run no other ork command.
METHOD: prove the cause with runtime evidence or path:line, name the smallest change, and give proof commands that fail today. Write no file. Put the result in your report.
DECISIONS (binding):
- <...>
RULED OUT (do not try):
- <...>
```

### implement and design

The dispatch:

```
<RULES LINE>
Then read <brief file> completely. It is your task.
REPO: <the worktree path ORK attempt-new printed>. Your shell may start elsewhere: run every command as `cd <REPO> && <command>`, and never read or write outside REPO except the brief file.
SETUP: <command, run once in REPO before anything else | none>
COMMIT: yes, on your current branch, message "<task title>"
```

The brief file:

```
ROLE: <implement | design>
TASK: <one sentence, an observable outcome>
SKILL: <path to SKILL.md | none>
DECISIONS (binding):
- D<n> <...>
RULED OUT (do not try):
- <...>
CONTEXT:
- <...> | source: <...>
PITFALLS:
- <...>
EDIT: <path[:lines]>, <...>
CREATE: <path>, <...>
DO NOT TOUCH: <paths, and always the brief directory plus every SKILL.md this brief names>
INTERFACES (must match exactly):
<signatures, verbatim>
PATTERN: copy the shape of <path:start-end>
ACCEPT: <command with no absolute path, run from REPO> -> <expected pass signal>
BEFORE: <the same command on today's tree, plus the output or exit code that proves the gap | n/a: the work adds a capability, so no failure exists yet>
TIMEBOX: <minutes, or none>. On expiry report STATUS: PARTIAL with what is done and what is left, then stop.
STOP IF: <conditions that mean BLOCKED>
```

Every path is relative to REPO. EDIT and CREATE each stay on one line, comma
separated; `overlap.sh` and `ORK verify` read them. Write the brief once to any
file and pass it to `ORK task-add --brief`; ork keeps the text, and implementer,
reviewer and retry read the same file. The brief names no checkout and no commit
mode, and holds no absolute path of the repository.

### review

```
<RULES LINE>
ROLE: review
REPO: <the attempt's worktree path>. Run every command as `cd <REPO> && <command>`. Do not edit, commit or leave files behind.
DIFF: git diff <base> <head>   (both from `ORK attempt-show <attempt>`)
ORIGINAL BRIEF: read <brief file> completely (or `ORK attempt-show <attempt> --brief` prints it if the file is gone). Its ROLE line is the implementer's; your ROLE is review. Its DECISIONS are binding on the change: a change that breaks one is a critical issue.
ROUND: 1
```

Round 2 (the only re-review; SKILL.md, Review gate) sets `ROUND: 2`, sets DIFF
to the fix only (`git diff <old head> <new head>`), and adds (ork prints it from
`--previous-blockers <file>`):

```
PREVIOUS BLOCKERS (check each: fixed | not fixed, with proof):
- <the blocking finding, verbatim>
```

A plan review replaces DIFF and ORIGINAL BRIEF with
`PLAN: run python3 <skill dir>/scripts/ork.py plan-show <job> and review it. Run no other ork command.` and asks
whether the cause is proven, the change is the smallest, and the proof would fail
today.

### retry

`ORK dispatch <new attempt> --previous-failure <file>` prints it:

```
<the dispatch of the first attempt, every line>
PREVIOUS ATTEMPT FAILED:
<command>
<verbatim output>
<path:line of the fault, if known>
Fix this. Everything else in the brief still holds.
```

When the retry escalates the model (section 2), change only the worker's model,
never the brief.

## 4. Reading reports

Format checks are in `SKILL.md` step 5. After them, handle the two upward
sections every role may send:

**QUESTIONS** (worker could not decide). Sort each one:

1. The plan or a source already answers it: answer it in the retry or the next
   brief, and add the answer as CONTEXT or a Decision so the next worker has it.
2. Running something settles it: send a `lookup` or `scout`.
3. It is product, preference, cost or a one-way door: ask the user, with the
   worker's options and your recommendation. `ORK note <job> question` until they
   answer, then `ORK decide ... --by user` and `ORK note-close`.

**ASSUMPTIONS** (worker made a reversible local choice). Check each against
the plan's decisions. One that contradicts a decision is a fix-now finding. One that
the user would care about goes to them as a one-line note, not a question.

Then record what the report proved: `ORK note <job> context | ruled-out | pitfall
'<...>' --source '<...>'`, so the next brief carries it. ork records the state
changes itself.

## 5. When the user changes their mind mid-run

1. `ORK decide <job> '<new text>' --replace <n> --by user`.
2. `ORK uses <job> D<n>` lists every task whose brief carried it, and what to do:
   a running worker: cancel it (harnesses.md), then
   `ORK attempt-set <attempt> --state kept --note 'stale: D<n> changed'`; a merged
   task: ask the user whether it needs rework, never undo merged work on your own.
3. Tasks that do not use the decision keep running.
4. Rewrite the affected briefs, `ORK attempt-new` for each stale task.
5. Tell the user in one line what was cancelled and what keeps running.

## 6. Talking with the user

Fixed shapes for what orkestra sends the user. Plain lines, no tables (they copy
them), in their language. Modes and commands: `modes.md`.

### 6.1 Kickoff card

Sent once when entering `full send` or `night` (modes.md, preflight). Everything
missing goes in this one message.

```
<mode> · until the queue is done · <n> jobs
Jobs:
1. <plan name>: done when <done condition>
2. ...
Need from you:
1) <question> a) <...> b) <...> (my pick: a, because <one line>)
Authorizations (defaults, already in force; name only what to turn off, e.g. "merge no"):
commit: yes · push: yes · PR: yes · merge: yes · parallel: yes, no cap · delete outside the plan: no · deploy or remote changes: no · sudo: no · Opus: yes · shutdown at end: no
Access checked:
<host or service> ok · <host> FAILED (<one line>) -> <what that blocks>
When the queue runs dry: <stop | plan more | next jobs> (default: plan more)
```

### 6.2 Runs

A run is one mode session (night, full send, ...), stored in ork so a new or
compacted session can continue: `ORK run-start --mode <mode> [--until <HH:MM>, only if the user named one]
--end-action <none | stop services | shutdown> --when-dry <stop | plan more |
next jobs> --authorized <commit,push,pr,merge,parallel,opus minus what the user turned
off>`. `ORK run-note service '<command> | <URL> | <pid>'` for what `show`
started, `ORK run-note parked '<...>'`, `ORK run-show`, `ORK run-end --brief
'<brief>'`. The run's `authorized` is the only source of permission during the
run.

### 6.3 Status card

Answer to `status`, "where are we", "how many waves". `ORK status` prints these
groups from the database; send them in this order, empty groups left out:

```
Decided for you: <job> D<n> <text>           # every decision not recorded with --by user
Waiting on you: <job> | <question or failed attempt>
Kept for you: <attempt> | <why>
Running: <attempt> | <note>
Review: <attempt> | verified or blocked, waiting for its review round
Landing: <attempt> | approved or PR open
Next: <job> T<n> <title>
Done: <job> | <merged>/<total> tasks merged
```

### 6.4 Brief

At the end of a night or full send run, and on `brief`. Built from `ORK status`,
`ORK plans` and `ORK log`, sent, and stored with `ORK run-end --brief`.

```
<mode> <start>-<end> · <n> tasks accepted, <n> failed, <n> parked
Done: <plan> | what changed | proof level | commit or tree id
Failed: <plan> T<n> | why, in one line | what was undone
Decided for you: <D-n text> | <plan>          # overturn with one word
Needs you: 1) <question> a) b) (my pick)
Next: the one step you would take first
```

### 6.5 Question batch

Every question to the user, in any mode, is numbered and has lettered options and
your pick, so they can answer "1a 2b". Ask all open questions together. Do not ask
something a run can settle.

### 6.6 Worker reports stay quiet

Never paste a worker report to the user. When one arrives: verify it, record what it
proved (`ORK note ... context | pitfall | ruled-out`), and tell the user one line
(`T3 accepted (sonnet) · 2 of 5 done`), or nothing in `night`. In cowork, if they
are in the middle of something with you, finish that first.

### 6.7 Closing card

Sent when a job closes. `ORK close <job>` prints the proof, merged PRs, what it
cleaned and what it kept; add the follow-ups:

```
Closed: <job> · <done | discarded>
Proof: <base branch> at <sha> | suite and done check passed
PRs merged: #<n>, #<n>
Cleaned: <n> attempts
Kept for you: <attempt> | <why> | answer "discard <job>" or "continue"
Review skipped: <attempt> | <the reason the user gave>
Follow-ups: <n>, offered as draft <job id> | none
```

## 7. Ending a job

All of it is `ORK`; these are the rules it enforces, so you know what a refusal
means:

- **Only what ork made.** ork removes only worktrees and branches it recorded
  (`ork/<job>/T<n>.<a>`). `ORK cleanup --dry-run` shows the rest as `not mine`
  and never touches it.
- **Only safe work.** A worktree and its branches go when the attempt is merged,
  superseded by an attempt that merged, or discarded after the user confirmed. Never
  with uncommitted files, never when the branch tip is not the recorded head
  (commits nobody reviewed). What cannot go is `kept` and shows under
  `Kept for you` until the user decides. Before anything unmerged goes, its head is
  written to the log; GitHub keeps a PR's commits under `refs/pull/<n>/head`.
- **After each merge:** `ORK clean <attempt>`.
- **Closing:** `ORK close <job>` refuses until every task is merged (or cancelled),
  nothing is live and every follow-up is triaged (`ORK followups <job> --promote
  <draft>` or `ORK note-close`), then runs the suite and the done check on the newest base,
  sweeps, and marks the job done. A task that failed twice is not final: ask the user
  (a) you take it over, b) drop the task, c) drop the job).
- **Discarding:** `ORK discard <job>` lists and refuses; with `--yes --reason`
  only after the user confirmed. Every mode, night included.
- **After a crash or a night away:** `ORK reconcile` at session start and on
  `continue` settles PRs that merged or closed, attempts a crash left `planned`,
  and pending cleanup. ork cannot be woken by GitHub, so also run it on every
  wake while a PR is waiting on checks.
