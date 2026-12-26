# Live agent events

The desktop window shows what an agent does while it does it. The program `ork-read` reads the session file of an agent CLI and writes events, and the window shows them. This page is the contract between the two. It describes format 1.

| What | Where |
|---|---|
| the format, what is hidden and what is not | this page |
| the rules | [`blood/rules.json`](../blood/rules.json) |
| made-up sessions, texts and commands, each with the answer it has to give | [`blood/tests/`](../blood/tests/) |
| the reader, how it is built and tested | [`blood/README.md`](../blood/README.md) |

No part of the window exists yet. The stream that it will show comes from two commands: `ork watch` follows the loops that run, and `ork replay` tells one loop from its start. Both start one `ork-read`, give it the orders below and pass its lines on unchanged; [The `ork` CLI](cli.md#live-events) says how they are called.

## The stream

Events are one JSON object per line, and the kind of each event stands in `k`.

- The kinds do not depend on one agent CLI. The reader knows the files of `claude`, the only CLI whose rounds ork runs. Another CLI gets a part of its own in the reader and gives the same kinds.
- Whoever reads events ignores keys and kinds that they do not know. New ones may come.
- A changed meaning of a key or of a kind raises the format.
- Events stand in the order of the lines of the session file, also when the times in them are not in order. The events of several files can stand between each other.
- Only the fields on this page leave a session file. Prompts, system texts, settings, environment, copies of requests and what an unknown kind of line holds never do. A prompt that an agent hands to a sub-agent is a prompt too.

A limit counts letters. Secrets are hidden first and a text is cut after that, so no half of a secret stays. A text that is cut keeps its start, and `left` says how many letters are missing. Of an output the first 1000 and the last 3000 letters stay, with a line `[...]` between them, because the result of a command stands at its end.

## Keys of every event

`hello` and `end` have only `k` and what their tables say. Every other event of a session file has these. An event of ork, `unit`, `test` with `by` `ork` and `gap` with `skipped`, comes from no line of a session file: the first two have no `at`, and the `gap` has no `t`.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `k` | text | required | 10 | the kind |
| `u` | text | required | 200 | the name that the `open` order gave the file |
| `at` | text | required | 240 | the place behind the line of this event: `<u>:<bytes>:<mark>` |
| `t` | number or null | optional | | the time of the line in seconds since 1970, to a hundredth. Null when the line has none |

`mark` is the CRC-32 of the first 256 bytes of the file, or `-` while the file is shorter. Give the last `at` to a new `open` order, and the events go on behind it. A line can give several events with the same `at`; the reader writes them together.

`ork-read` sends `u` back as it got it, so its limit is a duty of the caller. In the streams of `ork watch` and `ork replay` it is `L<loop>/u<seq>`.

Where a table says `word`, the value is one of a few words or a name that ork knows, not a text of a session.

## Kinds

### `hello`

The first event, the answer to the rules.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `v` | number | required | | the format, 1 |
| `reader` | text | required | 40 | the version of `ork-read` |
| `rules` | number | required | | the CRC-32 of the line with the rules, without its end and with an empty `exact`. Compare it, so that no other rules are at work |

### `end`

The last event of `once` and `sum`. `follow` ends without it. The `end` of `ork-read` has no keys.

An `end` that comes from ork has `why`. It is the last line of `ork watch` and `ork replay` when ork ends by itself. A signal, a closed stdout and a reader that dies give none.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `why` | word | optional | | why ork ended, see below |

- `done`: `ork replay` has told all.
- `missing`: there is no `ork-read`.
- `machine`: `ork-read` cannot be started on this machine.
- `version`: its `hello` has another format, or another checksum of the rules than the rules that were sent. Then no event of a session or of a unit comes.
- `updated`: the version file of this ork changed while it ran. The caller starts the new one.

### `say`

A text that the agent wrote.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `text` | text | required | 4000 | the text |
| `left` | number | optional | | letters that are missing |
| `sub` | number | optional | | 1 when a sub-agent says it |

### `call`

The agent uses a tool.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `id` | text | required | 8 | the end of the id of the call. Its `done` and `test` have the same |
| `do` | text | required | 10 | `read`, `edit`, `run`, `find`, `agent`, `answer`, `plan` or `other` |
| `cmd` | text | optional | 1000 | for `run` the command |
| `closed` | number | optional | | 1 for a `run` that is closed. It has no `cmd` |
| `left` | number | optional | | letters of `cmd` that are missing |
| `for` | text | optional | 200 | for `run` and `agent` what the agent says it is for |
| `path` | text | optional | 300 | the file or folder, without the folder that the agent works in |
| `line` | number | optional | | the line of `path` from which it is read |
| `what` | text | optional | 200 | for `find` without a `path` what is looked for |
| `name` | text | optional | 40 | for `other` the name of the tool |
| `sub` | number | optional | | 1 when a sub-agent calls |

### `done`

A call has its result.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `id` | text | required | 8 | the `id` of its call |
| `do` | text | required | 10 | the `do` of its call, `other` when the call is unknown |
| `ok` | flag | required | | false when the call failed |
| `s` | number or null | required | | seconds since the call. Null when one of the two times is missing |
| `closed` | number | optional | | 1 when the result is left out because the call is closed or unknown |
| `lines` | number or null | optional | | for `read` how many lines were read |
| `add` | number | optional | | for `edit` how many lines are new |
| `del` | number | optional | | for `edit` how many lines are gone |
| `diff` | text | optional | 12000 | for `edit` the lines, see below |
| `out` | text | optional | 4007 | the output of `run`, `find` and `other`, and of every call that failed |
| `left` | number | optional | | letters of `diff` or `out` that are missing |

A `diff` holds blocks. Each begins with `@@ <old> <new>`, the numbers of its first line before and after the change. Then come the lines, each behind a blank, `-` or `+`. A new file is one block that begins with `@@ 0 1`. The lines come from the result of the edit, not from its call, so an edit that failed has no `diff`.

What a `read` gives back is never shown, only the number of its lines.

### `test`

A run of tests has its numbers. It comes behind the `done` of its command.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `id` | text | required | 8 | the `id` of the call. An event of ork has none |
| `by` | text | required | 10 | `agent`: the numbers stand in an output that the agent made, so they are a claim and no proof. `ork`: ork recorded them |
| `ran` | number | required | | tests that ran, without those that were skipped by pytest and cargo |
| `bad` | number | required | | tests that failed |
| `skip` | number | required | | tests that were skipped |
| `names` | list | required | | names of tests that failed |
| `names[]` | text | optional | 200 | one name |

A `test` with `by` `ork` comes from ork, between the `start` and the `end` of a verify or trial step whose results per test ork recorded. It has no `id` and no `at`. `ran` does not count skipped tests, `bad` counts failed tests and errors, and `names` holds at most 20 of them. Without recorded results it does not come.

### `use`

The tokens of one answer of the model. It comes once for each answer, also when the answer has several lines.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `in` | number | required | | tokens read that were not in the cache |
| `cached` | number | required | | tokens read from the cache |
| `made` | number | required | | tokens written |

### `plan`

The list of steps that the agent keeps. It stands in place of the `call`, and replaces the plan before it.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `items` | list | required | | the steps in their order, 50 at most |
| `items[].text` | text | optional | 200 | one step |
| `items[].is` | text | optional | 40 | `pending`, `in_progress` or `completed` |

### `gap`

Something of the session is missing here, or the file began again.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `why` | text | required | 20 | see below |
| `name` | text | optional | 40 | the unknown kind |
| `bytes` | number | optional | | the length of the line |

| `why` | What happened |
|---|---|
| `compacted` | the agent CLI made its context shorter |
| `retry` | a request to the model failed and is sent again |
| `unknown` | a kind of line that the reader does not know. Each comes once |
| `unreadable` | a line that is no JSON |
| `odd` | a line that lacks what its kind must have |
| `too long` | a line longer than 4 MB (4 194 304 bytes). It is not read |
| `file changed` | the file has other content now. Forget the events of this `u`: it is read from its start |

ork has one more reason, `skipped`: the line was left out because `--past` named the place where it begins. `at` is the place behind it. `ork-read` itself never sends this reason.

### `sum`

`ork-read sum` gives this one event for each file and no other. It has `u`, but no `at` and no `t`.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `use` | list | required | | all tokens: `in`, `cached`, `made` |
| `files` | number | required | | how many files were edited |
| `n` | object | required | | how often each letter below came, and `add` and `del` for the changed lines |
| `test` | list | optional | | `ran` and `bad` of the last run of tests |
| `step` | number | required | | how many seconds one step of `act` has |
| `act` | list | required | | what happened when: steps since the entry before, letter, how often, and so on |

The letters: `r` read or found, `e` edited, `c` ran a command, `s` said something, `t` tests passed, `T` tests failed, `x` a call failed.

### `unit`

A round or a step of a loop starts or ends. It comes from ork. `start` stands before the first event of the unit and comes as soon as the unit runs, `end` stands behind its last. A step has no session file, so it has only these two and perhaps a `test`. `t` is the recorded start or end.

| Key | Type | Need | Limit | What it is |
|---|---|---|---|---|
| `is` | word | required | | `start` or `end` |
| `role` | word | required | | the role of the round, or the kind of step |
| `model` | word or null | optional | | with `start` the model, null for a step |
| `outcome` | word | optional | | with `end` how it ended |
| `usd` | number or null | optional | | with `end` its cost in USD |

### Events of the caller

The caller can send an event of its own through the reader with `pass`, such as `{"k":"unit","u":"L1/u2","is":"start"}`. Secrets in its texts are hidden, but nothing is cut and nothing is added.

## Orders

`ork-read follow` looks at its files four times a second until stdin closes. `ork-read once` reads what is there. `ork-read sum` counts. Each takes orders on stdin, one JSON object per line:

| Order | What it does |
|---|---|
| `{"do":"rules", ...}` | must be the first: the content of `blood/rules.json`, and in `exact` a list of the secrets that ork knows. The answer is `hello` |
| `{"do":"open","u":"L1/u2","path":"/a/session.jsonl","from":0,"mark":null,"cli":"claude"}` | reads a file. `from` and `mark` come from an `at`, with null for `-`. For `sum`, `t0` is the time at which `act` begins and `step` its step, both in whole seconds |
| `{"do":"pass","e":{...}}` | sends an event of the caller |
| `{"do":"close","u":"L1/u2"}` | reads the rest of a file and forgets it |

An unknown order or an unknown rule ends the program with exit code 1 and a line on stderr that holds no content: no events are better than events with a secret.

## Reading a session file

- A half last line, one without an end, gives no event and nothing of it is shown. It is read when its end has come.
- A file can begin again with other content, also with shorter content. `gap` says so with `file changed`.
- A file that is not there yet is looked for again. Only plain files are opened, and no link to a file is followed.
- A result without its call has an unknown place. Its content is left out as if the call were closed.

## Closed calls

The content of a closed place is never shown: `.env` files, key files, files with logins, `~/.ssh`, `~/.config`, `/proc`, `/var/log` and the like. `no_content_paths` and `no_content_dirs` in the rules name them, and `no_content_except` names files such as `.env.example` that stay open.

A call is closed

- when any text of its input names such a place, also inside a longer word, behind a `$(`, or as a pattern that can match one. Only texts that the agent writes, such as `content` and `new_string`, and the `pattern` of Grep are not searched;
- when it is a command that prints the environment, a login or a log of the system, also behind `sudo`, `ssh` or `sh -c`, or inside a pipe. `no_output_words` and `no_output_code` name them;
- when it asks for the output of a background job whose call was closed, by its id or by a pattern such as `tasks/*.output`. `BashOutput` and `TaskOutput` are closed also when the call of the job is unknown; a command such as `cat` that names an unknown job is not.

What stands in `$(..)`, `<(..)` or backquotes is a command of its own and is checked like one, at each depth and also in double quotes. A path with an unknown beginning, such as `"$(git rev-parse --show-toplevel)/.env"`, `$X/.env` or `*/.env`, is judged by its end. The work for one command grows with its length and has a ceiling: a command that is too deep or too much to follow is closed.

Then no event has its output, its changed lines or its command text. Its `path` and `for` can show.

In doubt a call is closed. So a harmless command is closed too when it only names such a place, such as `ls ~/.config`.

## Secrets

These are hidden in every text, also when colour codes stand inside them:

- secrets that ork knows, also as they stand in JSON;
- private keys, also one whose start or end is cut off or whose lines have something in front of them;
- tokens by their start, such as `ghp_`, and long random words that have capitals, small letters and digits;
- the value beside a name that marks a secret, whatever the value looks like: `DB_PASS=x`, `"apiKey": "x"`, `--token x`, `Cookie: x`, `<password>x</password>`. The name has `password`, `token`, `secret`, `pass`, `pwd`, `api key` or the like as a part, in any case of letters, with `_`, `-`, `.` or nothing between the parts;
- each word near such a name that looks like a secret, whatever stands between them: in the same line, in the next line and in the same JSON object. It looks like one when capitals, small letters, digits, signs or letters that no word has beside each other change often in a short space. The names of logins count too: `-u name:` and `://name:x@`;
- the user and the password in an address, and passwords behind `curl -u name:`, `sshpass -p`, `mysql -p` and other flags in the rules;
- mail addresses, and the folder of a user below `/home`.

`[hidden]` stands in their place, `[mail]` for a mail address and `~` for the folder of a user.

A value in quotes ends at its closing quote. Any other value ends at white space, in a command also at `;`, `|`, `&` and brackets.

Code that only fetches a value stays, such as `token = read_token(x)`, and so do types and empty values, such as `token: str`. Other code beside such a name is hidden too, and near such a name some code that is dense in signs, which is no secret. Names that only count, such as `max_tokens`, mark no secret.

## Known limits

No rule finds everything. These can show:

- a password without a name or a flag beside it;
- a short password in a place that has no rule of its own, also when its name stands near: in a sentence, a cell of a table, a column of a CSV file, `printf 'password=%s' x`. There only the look of a word counts. So a password that reads like a word shows at any length, one of digits only shows too, and now and then a short one of hex letters, of small letters and digits, or of brackets and quotes;
- a password with quotes or backslashes in a command that stands in a string in a string;
- a password that looks like a placeholder, such as `<name>`, `{name}` or `$NAME`, or like a path, such as `./name`;
- 40 hex letters and 64 hex letters without a name: they look like a commit and a checksum;
- a random key without a name that has few digits: of 24 letters and digits about a quarter show, of 32 one in twelve, of AWS secrets with `/` in them one in eight;
- a secret that is encoded, for example in base64, or written in pieces;
- a password with quotes in an address that is not encoded;
- the output of a command that is built or decoded while it runs;
- the output of a script that an earlier step wrote;
- a login that a tool prints and no rule names, such as an entry of `crontab -l`;
- the environment in other code than the rules name;
- a search over a whole folder that also reads a closed file;
- a home folder outside `/home`.

In the test data `limit` names the line of this list that a case belongs to.
