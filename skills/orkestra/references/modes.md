# orkestra modes

How much the user is in the loop. One mode at a time; the default is `cowork`. The user
switches by saying the mode's name in any language, at any time. The card formats
named here (kickoff card, status, brief, question batch) are in protocol.md
section 6. `ORK` is the ork tool (SKILL.md). A run (one mode session) is stored
in ork: `ORK run-start`, `run-note`, `run-show`, `run-end`.

| Mode | The user says, for example | The user is | Orkestra decides alone | Orkestra stops for |
|---|---|---|---|---|
| `cowork` | cowork, let's do it together (default) | here, working with you | reversible local choices inside an agreed design | every design fork, scope change, user-visible choice; shows each wave before dispatch |
| `plan` | plan mode, only plan | here, thinking | nothing that changes a repo | forks, as cowork |
| `full send` | full send, go fast | here, wants speed | also product forks: takes its own recommendation and writes it as a Decision `by: orkestra (full send)` | one-way doors that are not authorized |
| `night` | night mode, I'm going to sleep, run without me | away | as full send | nothing: blocked work is parked, the rest goes on until the queue is done |

## Entering a mode: the preflight

On a switch to `full send` or `night`, before dispatching anything:

1. Read what is already known: `ORK plans`, `ORK plan-show` for each, `ORK run-show`.
   Only what is missing becomes a question.
2. Build the queue. Every job in it needs to be in `next` (done condition, repo,
   suite, the ACCEPT and decisions of its first task). For a draft, list the forks you can see
   and ask them now; a fork you cannot settle now leaves the draft to a `plan`
   worker during the run, and its implementation waits for the user.
3. Run `ORK preflight <job>` for every job in the queue: it fetches origin and warns
   when the plan was written against a base that has moved (a scout re-checks such a
   plan before its briefs), and runs SETUP and the suite on the newest base. Then
   `ORK brief-check` each first-wave task. Several jobs that share decisions or must
   run in order go in one program (`ORK program-new`, `ORK plan-set <job> --program
   <id> --after-jobs <job,...>`); ork then orders them, so you do not.
4. Look ahead for blockers. For each job, walk its tasks and list every host,
   secret, login, service and permission it will touch. Test access now (for
   example `ssh -o BatchMode=yes -o ConnectTimeout=5 <host> true`,
   `gh auth status`, a `curl` to the service). A secret the user must give goes
   through your harness's private secret prompt (T3: `request_secret`), never
   a chat message, and now, not at 3 am.
5. Show the authorizations (protocol.md 6.1) with their defaults. They are in
   force already; the user only names what to turn off or on. Do not wait on them.
6. Night only: the end action and what to do when the queue runs dry. Do not
   ask for an end time; a night run goes until its queue is done. If the user
   names a time anyway, use it.
7. Send it all as one kickoff card. The user answers once ("ok", or "1a 2b merge no").
   Then `ORK run-start --mode <mode> --end-action <...> --when-dry <...>
   --authorized <defaults minus what the user turned off>` (add `--until <HH:MM>`
   only if the user named a time), and start. From then on, every instruction the user
   gives goes in `ORK run-note user '<their words>'` the same turn.
8. Make sure the watchdog runs (once per machine): `ORK watchdog --units` prints a
   systemd user timer; install it, and set `ORK config-set watchdog.wake '<command>'`
   to what should happen on a stall (harnesses.md). A session that dies or stops at
   night is then noticed within minutes instead of in the morning.

If the user says "night mode" and leaves without answering, use the defaults on the
card (push, PR and merge included), run only the jobs whose plans are complete,
and run `plan` workers on the rest. Never take an authorization that is off by
default.

A switch to `cowork` or `plan` needs no preflight: say the mode in one line.

## cowork

The procedure in SKILL.md as written. Before each wave, one line per task (what,
model) and wait for the user's go unless they already said go for this plan. After
an accepted task that changes something they can see, offer `show`.

## plan

Only `lookup`, `scout`, `plan` and plan `review` workers. Output is plans in ork:
cause, change, decisions, notes, tasks; a draft goes to `next` with
`ORK plan-move <job> next` when its gate holds. No repo file changes, no commits. Ends with the list of plans now ready, which is what a
later `night` or `full send` runs.

## full send

- No confirmations on anything reversible. Parallel, PRs and merges run as in
  every mode (SKILL.md, Procedure).
- A product or design fork: take your recommendation, write it as a Decision
  (`ORK decide <job> '<text>' --by 'orkestra (full send)'`), and carry on. Every status and brief lists these
  decisions first, so the user can overturn one with a word; overturning one follows
  protocol.md section 5. Promises are the exception: only the user approves one
  (protocol.md section 8). Note the approval as a question and keep the rest moving.
- A one-way door that the run does not authorize: park that task
  (`ORK note <job> question '<...>'`), ask it in the next question batch, keep everything else
  moving.

## night

Everything in full send, plus:

- **Nothing waits for the user.** A question goes to the parked list, and the job
  moves to its next independent task. No gate the user did not set blocks anything:
  a check you think is missing becomes a parked question, not a wait. Every complete plan in the queue runs at
  the same time, not one after another; plans in one repo share waves as
  `overlap.sh` allows (SKILL.md, Procedure step 4).
- **End.** The run ends when the queue is done and nothing is running, or when
  the user comes back and says so. If the user named an end time, ork refuses
  `attempt-new` after it and `ORK watchdog` reports PAST END; then dispatch nothing new, cancel what cannot finish
  within 15 minutes (`ORK attempt-set <attempt> --state kept --note 'cancelled
  at end time'`). Then close the jobs that can close (`ORK close`), write the
  brief, `ORK run-end --brief '<brief>'`, and do the end action.
- **Queue runs dry.** Do what the run says (`when_dry`):
  - `stop`: write the brief and do the end action.
  - `plan more`: run `plan` workers on drafts, and write new drafts for
    follow-ups found during the run. Nothing is implemented.
  - `next jobs`: take more plans in `next` (`ORK plans --state next`), oldest
    first. Only plans that are complete.
- **Push notifications.** Send one only when every remaining job is blocked on
  the user, or something risks data or a running service. Never for progress.
- **End action.** `none`, `stop services` (what `show` started), or `shutdown`
  (`systemctl poweroff` on Linux, `sudo shutdown -h now` on macOS). Shutdown only when the run authorizes it, and only
  after `ORK run-end` stored the brief.
- **Morning.** The brief is the first thing the user sees. When they write anything
  ("good morning", "brief", "what happened"), answer with the brief if they have
  not read it.

## Commands

The user may type these, alone or in a sentence, in any language; match the
meaning, not the exact words. They mean the same in every mode:

- `status`: the status card.
- `brief`: the brief since the last brief, or since the run's start.
- `continue`: `ORK reconcile`, `ORK handoff`, then carry on. After a compacted or
  new session, rebuild state from ork, not from memory.
- `stop <job>`: cancel that job's running workers and
  `ORK attempt-set <attempt> --state kept --note 'stopped by the user'` for each;
  their worktrees stay. `stop` alone stops all.
- `close <job>`: `ORK close <job>`.
- `discard <job>`: show `ORK discard <job>` (what will be thrown away); on the
  user's ok run it with `--yes --reason '<their words>'`. Always asks, in every
  mode.
- `clean up`: show `ORK cleanup --dry-run`; on ok `ORK cleanup`.
- `1a 2b`: answers to the last question batch, by number.
- `show`: start what the user needs to try the result (app, server, network),
  and give them the URLs and the commands that started it. Record each with
  `ORK run-note service '<command> | <URL> | <pid>'`.
- `close them`: stop everything `show` started (`ORK run-show` lists it), and
  nothing else.
- `no parallel`: run tasks one at a time until the user turns parallel back on.
  Parallel is on by default, with no cap.
- `<mode name>`: switch mode, with its preflight.
