# Live agent events

The desktop window shows what an agent does while it does it. A reader turns the session file of an agent CLI into events, and the window shows them. This page is the contract between the two. It describes format 1. No reader and no part of the window exists yet.

## The stream

Events are one JSON object per line, and the kind of each event stands in `kind`. The first event is `hello`.

- No kind depends on one agent CLI. What is special to one CLI stands in the rules that read its files.
- A reader of events ignores keys it does not know and kinds it does not know. New keys and new kinds may come.
- A changed meaning of a key or of a kind raises the format.
- Events stand in the order of the lines of the session file, also when the times in them are not in order. Nothing is sorted by time.
- Only the fields of the format leave a session file. Prompts, system texts, settings, environment, copies of requests and unknown kinds of entries never do. A prompt that an agent hands to a sub-agent is a prompt too and is left out.

Texts have a limit in characters. Secrets are hidden first and a text is cut after, so that no half of a secret stays. A text that is too long keeps its start. `done.output` keeps its end, because the result of a command stands there.

`time` is the time that the session file gives for the line, as it stands there.

## Kinds

### `hello`

The stream starts.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `format` | number | required | | the format of the events, 1 |
| `rules` | number | optional | | the `version` of the rules that were used |
| `time` | text | optional | 40 | |

### `end`

The stream ends: the reader will send no more.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `reason` | text | optional | 200 | why |
| `time` | text | optional | 40 | |

### `unit`

One session of an agent starts, such as a round of a loop or a sub-agent. The events after it belong to it.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `id` | text | required | 100 | a name for the session |
| `role` | text | optional | 40 | what the session does |
| `title` | text | optional | 200 | its task |
| `time` | text | optional | 40 | |

### `say`

A text that the agent wrote.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `text` | text | required | 2000 | the text |
| `time` | text | optional | 40 | |

### `call`

The agent uses a tool: it reads a file, changes lines or runs a command.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `id` | text | required | 100 | names the call |
| `tool` | text | required | 80 | the name of the tool |
| `path` | text | optional | 500 | the file or folder |
| `description` | text | optional | 500 | what the agent says the call is for |
| `command` | text | optional | 2000 | the command that runs |
| `edits` | list | optional | | the changes of a file |
| `edits[].old` | text | optional | 2000 | the lines that are replaced |
| `edits[].new` | text | optional | 2000 | the lines that are written |
| `time` | text | optional | 40 | |

A call of a closed command has no `command`, and a call on a closed place has no `edits`. Such a call may show its `tool`, `path` and `description`.

### `done`

A call has its result.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `id` | text | required | 100 | the `id` of its call |
| `ok` | flag | optional | | false when the call failed |
| `output` | text | optional | 4000 | the output of a command |
| `withheld` | flag | optional | | true when the content is left out |
| `time` | text | optional | 40 | |

### `test`

A run of tests has its numbers.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `id` | text | optional | 100 | the `id` of the call that ran them |
| `passed` | number | required | | tests that passed |
| `failed` | number | required | | tests that failed |
| `skipped` | number | optional | | tests that were skipped |
| `time` | text | optional | 40 | |

### `use`

The tokens of the model that one answer used.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `input` | number | optional | | tokens read |
| `output` | number | optional | | tokens written |
| `time` | text | optional | 40 | |

### `plan`

The list of steps that the agent keeps. A new `plan` replaces the one before.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `steps` | list | required | | the steps in their order |
| `steps[].text` | text | required | 200 | one step |
| `steps[].state` | text | optional | 20 | `pending`, `in_progress` or `completed` |
| `time` | text | optional | 40 | |

### `host`

The program that runs the agent. It never names the machine or its user.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `name` | text | required | 80 | the agent CLI |
| `version` | text | optional | 40 | its version |
| `time` | text | optional | 40 | |

### `gap`

Something of the session is missing here.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `reason` | text | required | 200 | why |
| `lines` | number | optional | | how many lines are missing |
| `time` | text | optional | 40 | |

## Reading a session file

- A half last line, one without an end, gives no event and nothing of it is shown. It is read when its end has come.
- A line longer than `line_max` is not read at all. A `gap` says that something is missing.
- A session file can start again with other content, also with shorter content that begins as the old one did. A `gap` says so and the events go on with the new content. None shows a text that neither content allows.
- A result without its call has an unknown place. Its content is withheld as if the place were closed: its `done` has `withheld` true.

## Closed places

The content of closed places is never shown: `.env` files, key files, `~/.ssh`, `~/.config` and `/proc`, `/var/log`, and commands that print the environment, a token or a log of the system, also inside a pipe.

The expressions in `closed` are searched in the input of a call, in the keys that `places` names: `file_path`, `notebook_path`, `path`, `command` and `glob` for every tool, and also `pattern` for Glob. The `pattern` of Grep is a text to look for and is not searched.

When one of them matches, the call is closed. Its result, what it writes and its command text are in no event, neither whole nor in part. Its `done` has `withheld` true.

## Secrets

The rules in `secrets` hide known forms of tokens, private keys (also one that is cut at its end or its start), passwords in an address, authorization and cookie headers with their parameters, also quoted ones, and the value beside a name that marks a secret. They remove colour codes first, so a secret with codes inside is found.

A value is hidden when the name beside it ends, in any case of letters, in `password`, `passwd`, `passphrase`, `secret`, `token`, `api_key`, `access_key`, `secret_key`, `private_key` or `credential`. The underscore may also be a hyphen or be missing: `DB_SECRET`, `clientSecret`, `apiKey`, `--api-key`. A value beside such a name is hidden also when it is ordinary code, such as `token: str`. Names such as `max_tokens` or `token_count` do not end in one of these.

## Known limits

A list of patterns cannot find everything. These can be shown:

- a password in running text without a name beside it;
- a secret that is encoded, for example in base64;
- a secret beside a name that is not in the list above, in a form that no other rule knows;
- a value without quotes that begins with `=`, `>` or `~` right after `NAME=`, because `==`, `=>` and `=~` are code;
- a way to a closed place that no pattern knows, such as a script that opens the file itself, or a search over a whole folder that also reads a closed file;
- a piece from the middle of a key of several lines, without its first and last line.

## The data

The rules and the made-up test data are in [`cli/references/agent-events/`](../cli/references/agent-events/). A reader and a window can both build against them.

### rules.json

| Key | What it holds |
|---|---|
| `version` | a whole number. A change of the rules raises `version` |
| `mark` | the text that is put for a secret |
| `line_max` | the longest line that is read, in characters |
| `take` | for each `type` of a session entry the paths that may be used, such as `message.content[].text`. What is not listed never leaves the session file |
| `places` | the input keys of a call in which `closed` is searched: `*` for every call, the name of a tool for that tool alone |
| `closed` | regular expressions of closed places and commands |
| `secrets` | a list of rules, applied in their order. Each is an object with `pattern`, a regular expression, and an optional `mark` of its own. Each match becomes that `mark`, or else the common `mark`. A group named `keep` at the start of the match stays |

The expressions are those of the Python module `re`. `take` and `places` have the shape of the session files of the `claude` CLI, the only one whose rounds ork runs. Another CLI gets rules of its own; the kinds of events stay the same.

### secrets.json

`secrets` gives each made-up secret a name and its parts. Joined, the parts are the value. They are stored apart so that no token stands whole in a file.

Each entry of `cases` has:

| Key | What it holds |
|---|---|
| `form` | how the secret stands: `plain`, `name`, `json`, `json-in-string`, `yaml`, `header`, `address`, `option` or `colour` |
| `of` | the names of the secrets that the case is for |
| `text` | the text before the rules. `{{secret}}` stands for the value, escaped once in `json` and twice in `json-in-string` |
| `shown` | the text after the rules |
| `limit` | only for a known limit: its words in the list above |

The rules give the same `shown` when colour codes stand between the parts.

### sessions

Each folder of `sessions/` is one case. `session.jsonl` is the made-up session file, and `expected.jsonl` holds the events that it gives. `session-2.jsonl`, where there is one, is the later content of the same file.

`{{name}}` in these files stands for the secret of that name, escaped as in a JSON string. `{{x*300000}}` stands for that many letters x, so that long cases stay small. Both marks are filled in before a line is read, and in `expected.jsonl` before its texts are compared.
