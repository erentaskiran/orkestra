# Agent harnesses

Starting, tracking, and cancelling background workers is the only part of orkestra that depends on the agent harness. Everything else runs through `ork.py`, `git`, and `gh`.

## What a harness needs

To run orkestra as designed, a harness must be able to:

1. Start a worker asynchronously in the background so the main conversation never blocks.
2. Select a model per dispatch (Haiku, Sonnet, or Opus per [protocol.md](protocol.md), section 2).
3. Start the worker with only the dispatch text and no parent conversation history.
4. Return a worker identifier that the orchestrator can record (`python3 <skill dir>/scripts/ork.py attempt-set <attempt> --thread <id>`) and use to cancel the worker.

## Worktrees and working directory

`ork attempt-new` creates the git worktree before dispatch. Start workers in the shared checkout rather than asking the harness to create a second worktree; the dispatch instructs each worker to run every command inside `REPO:` and never read or write outside it.

Workers inherit the session's working directory and hooks, so start orkestra from the target repository whenever possible.

## Harness support

| Harness | Status | Dispatch | Model selection | Cancel | Secrets |
|---|---|---|---|---|---|
| T3 Code | Tested end to end | `delegate_task` (`mode: "async"`, `isolation: "shared"`) | `target.model` and `target.options.effort` | `task_cancel` | `request_secret` |
| Claude Code | Documented, not yet tested | `Agent` (`run_in_background: true`) | `model` (`haiku`, `sonnet`, `opus`) | `TaskStop` | Harness-specific |
| Other harnesses / CLI | Documented, not yet tested | `spawn_agent`, `pi`, or background CLI | Harness-specific | Harness or process cancel | Harness-specific |

## T3 Code (tested)

- Call `orchestrator_capabilities` once before the first dispatch.
- Dispatch with `delegate_task` using `isolation: "shared"`, `mode: "async"`, the task's `role`, and:
  ```json
  {
    "providerInstanceId": "claudeAgent",
    "model": "claude-<haiku|sonnet|opus>-5-5",
    "options": { "effort": "<medium|high>" }
  }
  ```
- Record the returned `taskId` with `ork attempt-set <attempt> --thread <id>`: `task_cancel` and `task_status` take the `taskId`, not the `childThreadId`.
- Do not poll; a finished worker wakes the parent thread.
- Cancel a worker with `task_cancel`.
- Request secrets from the user with `request_secret`, never in chat text.

## Claude Code (not yet tested)

- Dispatch with the `Agent` tool using `run_in_background: true` and `model: "haiku" | "sonnet" | "opus"`.
- Record the returned agent ID with `ork attempt-set <attempt> --thread <id>`.
- A finished background agent wakes the parent session.
- Cancel a worker with `TaskStop`.

## Other harnesses

Any harness that can launch a background agent with a chosen model can run orkestra, including Codex (`spawn_agent`), `pi`, or a background CLI call such as:

```bash
claude -p --model sonnet "<dispatch>" > report.txt &
```

If a harness cannot choose a model, tell the user and use what the harness provides. Never downgrade a task that the routing table assigns to Opus without asking first.

If you test orkestra on another harness, pull requests updating this file are welcome (see [CONTRIBUTING.md](../../../CONTRIBUTING.md)).

## Waking a stalled run

`ork watchdog` (run by the systemd user timer that `ork watchdog --units` prints)
exits 1 when a run has had no ork event for `watchdog.stale_minutes` (default 15)
or is past its end time. On a stall it runs the profile's `watchdog.wake` command
once per stale period, with the reason in `ORK_WATCHDOG_REASON`. What that command
can do depends on the harness:

- Any desktop: `notify-send orkestra "$ORK_WATCHDOG_REASON"` tells the user.
- A phone: a `curl` to a push service you already use (ntfy and similar).
- Claude Code CLI sessions: `claude --resume <session id> -p 'continue'` runs one
  more turn of that session headless. Not tested here.
- T3 Code: not tested; a scheduled task in the orchestrator's thread is the closest
  equivalent. Tell the user which one you set up.

## Fallback: no background workers

If your harness has no background-worker support, orkestra still works sequentially: run each task yourself inside its `ork attempt-new` worktree, one at a time, and keep `ork verify`, review, `ork land`, and `ork clean` unchanged.
