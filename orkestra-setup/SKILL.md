---
name: orkestra-setup
description: "Set up orkestra for this user: find out which agent harness and model providers are available, ask the user which model to use for each role, and save the answers as the orkestra profile in the ork database. Run once after installing, and again whenever the models or the harness change. Invoked with /orkestra-setup."
disable-model-invocation: true
---

# orkestra-setup

You configure orkestra for the user. You do not edit any skill file: the
answers go into the ork database as the profile, and orkestra reads the profile
at the start of every session (`ORK config-show`). The skill files stay as
installed, so `git pull` keeps updating them.

`ORK` means `python3 <orkestra skill dir>/scripts/ork.py`. This skill lives inside the
orkestra checkout, so the orkestra skill directory is the parent of this skill's
real path: `dirname "$(realpath <this skill's directory>)"`. With the default
install it is reachable as `~/.claude/skills/orkestra`.

Ask everything in one message, numbered, with lettered options and your pick
(the user answers like `1a 2c 3b`). Do not ask what you can find out yourself.

## 1. Check the install

Run `<orkestra skill dir>/install.sh --check` and `ORK config-show`. If a
required item is missing, tell the user how to install it on their OS and stop.
If a profile exists, show it and ask whether to change it or start over.

## 2. Find out what is available

- **Harness.** Look at your own tools:
  - `delegate_task` and `orchestrator_capabilities`: T3 Code.
  - `Agent` with `run_in_background`: Claude Code.
  - `spawn_agent`: Codex.
  - none of these: other (you will ask how to start a background agent).
- **Providers and models.** In T3 Code call `orchestrator_capabilities` (and
  its `search` for families the user mentions) and list every provider that can
  run a child task, with its models and options (effort or thought level). In
  Claude Code the choice is `haiku`, `sonnet`, `opus`. Elsewhere ask the user.
- **GitHub.** `gh auth status`: without it orkestra merges locally.

## 3. Ask

One message with these questions. Offer only models you found in step 2. Your
picks follow the shape of protocol.md section 2: a fast, cheap model for
lookups; a strong general model for research and normal implementation; the
strongest model for planning, review, design and hard implementation.

1. Model for `lookup` (find files, list what exists).
2. Model for `scout` (research, bug mechanisms).
3. Model for `implement` (normal changes).
4. Model for hard `implement` (data, auth, concurrency, public interfaces).
5. Model for `plan`.
6. Model for `review` (every task gets one; use the strongest model you trust).
7. Model for `design` (UI and UX).
8. Model for `write` (docs, READMEs, release notes, and the review of that prose).
9. Language to talk in (default: the language the user writes in).
10. Default authorizations: commit, push, open PRs, merge PRs, parallel workers,
   Opus. Pick which ones need a question first (default: none of these). Deploys,
   remote changes, deletes outside the plan, sudo and shutdown always ask.
11. Parallel workers at once (default: no cap).

For a harness that is "other", add: how do you start a background agent with a
chosen model, and how do you cancel it?

## 4. Save

Write each answer with `ORK config-set <key> '<value>'`. Keys:
`harness`, `dispatch`, `model.lookup`, `model.scout`, `model.implement`,
`model.hard`, `model.plan`, `model.review`, `model.design`, `model.write`, `language`,
`authorized`, `parallel`.

Write each model value exactly as the harness needs it, so orkestra can pass it
on unchanged:

- T3 Code: the `delegate_task` target as JSON, for example
  `{"providerInstanceId": "claudeAgent", "model": "claude-sonnet-5-5", "options": {"effort": "high"}}`
  or `{"providerInstanceId": "antigravity", "model": "gemini-4-neon", "options": {"thought_level": "high"}}`.
- Claude Code: `haiku`, `sonnet` or `opus`.
- Other: the exact command or tool arguments.

`dispatch` is one line on how to start a worker in this harness (for T3 Code:
`delegate_task, mode async, isolation shared; cancel with task_cancel <taskId>`),
plus how to cancel one.

The other keys take fixed shapes:

- `harness`: `t3`, `claude-code`, `codex` or `other`.
- `authorized`: a comma-separated subset of `commit,push,pr,merge,parallel,opus`
  (what holds without asking).
- `parallel`: a whole number, or `none` for no cap.
- `language`: a language name, for example `English`.

## 5. Prove it

Start one worker with the `model.lookup` value and this task:
`Read <orkestra skill dir>/references/worker-rules.md, then answer as ROLE: lookup: which
Python version is installed? QUESTIONS: 1. python3 --version`. Accept it only if
the report starts with `RULES: orkestra-v4`. If it fails, show the error, fix
the value with the user, and try once more.

## 6. Finish

Show `ORK config-show`, say the worker test passed (only if it did), and tell
the user how to start: open a session in their project and run `/orkestra`.
