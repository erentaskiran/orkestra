# ork, the desktop window

A GPUI window for Linux. It shows what the loops of ork do, and lets you answer what they ask. All it knows comes from `ork` commands: it opens no database and no file of ork, and starts no other program. (The window system opens the one web address, with `xdg-open`.)

## Run

    cd desktop
    cargo run --release

Needs Rust 1.95 or newer. `rust-toolchain.toml` picks 1.101.0 when cargo comes from rustup. To build it needs the headers of wayland, xkbcommon and xkbcommon-x11. It runs on Wayland and X11.

It needs an ork that has `ork snapshot` with the `spans` of each loop, and `ork loop answer`; it says so when ork is older. It looks for ork in this order:

1. `ORK_PROGRAM`, the path of `ork` or of `ork.py`
2. `ork` on `PATH`
3. `~/.local/bin/ork`, `/usr/local/bin/ork`, the `current` one below `~/.local/share/orkestra-cli`, `~/.local/share/orkestra-src`, and the checkout that `~/.claude/skills/orkestra` leads to

`ORK_STATE` and the other variables of ork go on to ork as they are. To try actions, give it a copy of the state, never the real one.

The window keeps one file: `orkestra-desktop/window.json` below `XDG_STATE_HOME`, else below `~/.local/state`. It holds the colours, when you chose them, and, apart for each `ORK_STATE`, the words for a question that ork has not taken, the new work that you wrote or gave and that ork has not confirmed, the ended works that you have put away, and how far the setup is: whether it was open, whether ork was seen to be set up, whether you go on without GitHub, and the name of the job that the window made. Only you can read it. It is written whole or not at all, and a broken one counts as empty. Of two windows that are open at once, the last to write wins, but new work belongs to the window that took it for as long as that runs.

`orkestra-desktop --play <folder>` shows recorded works instead, follows files that grow, sends nothing and keeps nothing. The folder has one `L<id>.jsonl` for each work, the live events of ork in format 1, and `day.json`, an answer of `ork snapshot`. `tests/fixtures/strings` is a small made-up one. Records of real work can hold secrets and stay out of the repository.

## How it is built

One line stands in the window: now. Left of it each line of code is a string, from its birth on, and as thick as what it has survived. Right of it the same line is letters of the same weight, at the same height.

| File | Does |
| --- | --- |
| `wire.rs`, `wire/` | the only place that knows the JSON of ork, its command lines and its words for things |
| `ork.rs` | finds ork, runs it, ends a read after 15 s with all that it started, and says in plain words what went wrong |
| `model.rs`, `lack.rs` | what ork answers, without a word about the format, and why it begins no step |
| `keep.rs` | the file above |
| `machine.rs` | what `ork setup` says about this machine, and which steps are done, wrong or open |
| `guide.rs` | the setup: when it opens and closes, what runs, what came of it |
| `making.rs` | the commands that make a folder ready for ork, and how a half made job is taken up |
| `secret.rs` | a text that does not print itself, and the guard on the memory |
| `strings/` | the window |

In `strings/`:

| File | Does |
| --- | --- |
| `look.rs` | every colour, size, weight, time and spring. A change of the design is a change here |
| `event.rs`, `diff.rs`, `source.rs`, `model.rs` | events become works, units and lines with birth, death and proofs. Any time can be asked for |
| `past.rs` | from the snapshot: what is usual, when a work may be done, the money of each day |
| `ask.rs` | a question of a work, from what ork says about its stop |
| `feed.rs` | the one trait for where works come from, and the recorded folder |
| `client.rs`, `watch.rs` | the same for ork: its snapshot again and again, and its live events, started again after a fall behind the last event of each unit. A line on which the reader dies twice is passed, and only its work loses sight of what runs |
| `keys.rs`, `hand.rs`, `hand/`, `brake.rs`, `find.rs`, `clock.rs` | what each key does in each state, as a table, and what comes of it. They draw nothing and send nothing |
| `hand/acts.rs` | the one way that each act goes: prepared, held for 8 s, sent, taken by ork. The other files of `hand/` have one subject each: questions, the queue, the brake, a command, ended works, fields, and going from scene to scene |
| `new_work.rs` | the field for new work: a number for `ork issue <n>`, a sentence for `ork issue --new`, and where that will stand |
| `outbox.rs` | what the user decided, as commands of ork, on three ways beside each other: a stop never waits for GitHub |
| `axis.rs`, `lens.rs`, `space.rs`, `motion.rs` | places: of a time, of a line, of a work, and the springs that lead there |
| `band.rs` | one work on its way: its springs, and what just happened to its lines |
| `places.rs` | which row each work has now, and which works stood there before |
| `body.rs`, `river.rs` | the main scene: the code of a work as one body of strings, its way out of `main` and back into it |
| `strokes.rs`, `paint.rs`, `frame.rs` | draw the strings of an ended or merged work, the words and code, and all around them |
| `start.rs`, `start_page.rs`, `folders.rs`, `told.rs` | the way to the first work, ork itself, and what one work was told: pages of words and choices |
| `question.rs`, `trouble.rs`, `silence.rs`, `ended.rs`, `change_page.rs`, `find_page.rs`, `day.rs`, `weeks.rs` | one scene each |
| `pen.rs` | strokes thinner than a pixel, words, and letters while their size changes |
| `far.rs` | the pictures of the merged works in the day, by the painter. On the ground of the river and in the film rectangles of `pen.rs` cost less |
| `view.rs`, `view/` | the window: time, keys, mouse, when to draw again, and what `guide.rs` starts |
| `view/bar.rs` | the bar with the buttons of the window, only where the desktop draws no frame, as GNOME; the frame and its edges come from the library |
| `measure.rs` | only with the feature `measure`: runs a script and prints what frames cost |

- **Not guessed.** Lines that an agent only saw have no string. A review counts as passed when the next step begins, because the feed does not have its verdict, and so does a check of ork when the review follows, because ork does not record each run of its tests. Which line a finding means is not in the feed either, so no stroke is drawn for it. `held`, which says whether a test falls without some lines, is read but not in format 1 yet.
- **A key without its command is not drawn.** ork says in the help of `loop pause`, `loop cancel`, `loop end-command` and `issue` what it can, and is asked again when its version changes. A yes to a stop is exactly the command that the snapshot gave for it, with `--since`, so that it reaches no later question.
- **What is done goes out after 8 s.** Until then `←` takes it back. When the window closes, it goes out at once, and the window waits for ork at most 20 s. An answer carries the `since` that was read, so ork refuses it when the work moved on; then the question stands again with the answer in it, and says so. A refusal stays until the next key. SIGTERM, SIGINT and SIGHUP close the window like a click does; against a kill, each word that was given is on the disk before it goes out, until ork has said yes.
- **A question** is read whole: the page of its work scrolls. With `stop.choices` in the snapshot each question has numbered answers with their cost; a digit chooses, `→` takes the advised one, and your own words go beside them. Without that field there are only words. ork gets the chosen answers as text.
- **Out of the queue** is `ork loop cancel --queued` where ork has it. An older one could end a work that has just started, so there the window lets go of it as soon as the snapshot shows the start.
- **Ended without a merge.** One that ended by itself stays until you start it again or put it away with `x`. One that somebody cancelled, or whose issue a later work took up, is decided: it is not counted and in no list, and its page still offers a new start. Merged works leave the scene after 8 hours, and `f` still finds each of the snapshot by number or title. Lines and words of old works are dropped from memory after a day and read again when one is opened.
- **The past.** At the start `ork replay` tells the works of the last 8 hours that are over, one after the other, the newest first, with the least priority and beside the live events; an older one is read when it is opened. Each is put together away from the thread that draws, and comes into the scene as a whole. One that falls rests for a second while the others go on, and is given up after 5 falls; one that is silent for 30 seconds is given up too. It then stays as the snapshot knows it. Hours in which nothing worked are folded, also those since the last work, so that the river of the night is there in the morning.
- **New work.** `ork issue --new --dry-run` says once for each project where an issue would stand and who can read it. A refused one stays as a red row, and `n` opens it again with its text. A text can have several lines; the first one is the title.
- **Trouble** is only what ork says: a refused token, a runner that is off, memory or disk that has held work back for 5 minutes, a wait for the AI provider in each work, a missing login at GitHub. A key is drawn only where a command repairs it.
- **What stands is kept.** The river is a view of its own (`Standing` in `river.rs`) that GPUI paints again as it is, until its key changes: a new event, a second of the running works, another size. Only the last 160 px before the line are drawn in each frame, and only while something trembles. At rest there are no frames.
- **`ork watch` and `ork replay`.** The client is built and tested against a program that plays them. It takes the format of `docs/events.md`, `{"k":"end","why":…}` with `updated`, `missing`, `machine` or `version`, `--from` with the last `at` of each open unit, and `--past` with the places of bad lines: go on right behind them. Without them the strings of a running work have the colours of its stages from the snapshot: they show how far the work is, not single lines. An ork that is too old for them is named once; any other reason stands beside `main`. After `updated` the window starts the new one a second later.
- **Less motion.** The library does not ask for this wish on Linux. `calm.rs` asks the settings portal and listens to changes.
- **The painter** is written in Blood and comes from `blood/join` at the top of the repository, by the one path in `Cargo.toml`. It needs the Blood compiler, or `ORK_PAINT_DIR` with the library that is already built.
- **Frames.** None at rest. While something moves the window asks for the next one. `on_next_frame` and `inactive_frame_interval: None`, else a window without the focus gets 30 a second. With reduced motion all is at its goal at once; so it is without a graphics card, where time that runs gets 30 frames a second.
- **A press** does something only where it is let go on the same thing: the window compares what lies under the pointer both times (`Pressed` in `view.rs`). A press on the edge or the bar belongs to the desktop, which may keep the release for itself, so a move without the button forgets the press. While he writes, no press moves the focus: the page does not take it when the button goes down, and the open field gets it back when the button comes up.
- **Another frame.** A size that a frame has learnt, such as that of a question, counts from the next one. `cx.notify()` does nothing while a frame is drawn, so `draw` says whether it has learnt something, and then `paint` asks for the next frame itself.
- **Without an answer of ork** the river has no ground, no sums and no first work to give, only the trouble and the way to Ctrl+K.
- **Letters** are real text at rest. The window keeps the letters of each size for ever, so while a size changes they are masks that the graphics card scales.

## Setup

Someone who has only this window gets from here to the first work. The pages open by themselves when ork is not there or was never brought to work, and close by themselves when ork has work. Everybody else finds them with Ctrl+K. What is true is always what `ork setup` says; it is read at the start, when you come back to the window, after each action, once a minute while such a page is open or something points at a trouble, and else every 5 minutes. It can take 2 minutes when programs hang, and nothing waits for it.

- **ork.** When there is none and the package of this window has one, `ork install` runs from there, without a question. It refuses when another ork is on the machine; the window then says which, and how to use that one. Nothing of the user is replaced. When the package has a newer ork than the one that this window installed, that page offers the update; a user's own ork is never updated. `--anyway` is only ever said after the user was refused and then said yes to a question, for that one time: only when the refusal of ork names it, for the installation as for an update. An update that was refused and closed is not offered again until the runner has another owner or the window starts anew.
- **Commands for the system** are shown, and Enter copies them. The window runs none. Each has to work in a terminal that was open before: a program below the home has its full path with ~, because `~/.local/bin` is on no PATH until the next login when an installation has just made it. The same goes for `ork …` in the sentences of ork (`start::said_by_ork`), but never in words that can come from others: his own, those of `gh`, and what his tests print.
- **Token.** It goes from a masked field to the stdin of `ork token` and nowhere else. The type `Secret` prints as `[hidden]`, and what ork says is searched for it before it is shown. While the field is there, the process is not dumpable: no other program of the user can read its memory, and a crash writes none to disk. Copies in freed memory can stay until the window closes, and the clipboard has the token too, which the row says.
- **Closing the window.** `ork token`, `ork gh-login` and the making of a repository end with it, as a group, first as with ctrl-c. `ork install` and `ork service` go on: they write into a file without a name, not into a pipe that would break. After that the next start finds the true state.
- **Repository.** `plan-new`, `plan-set`, `plan-move` and `preflight`, each harmless when it ran before. A job that a cut off try left is taken up again: by its folder, or by its name and title when it has no folder yet.
- **First work.** With GitHub it is an issue. Without it, two fields take what to change and the command that proves it, and the page shows the commands before Enter runs them: `plan-show`, which says which numbers the tasks have, `task-add` with the next free one, and `loop start`. `task-add` replaces a task that is there without a word, so without a clear answer nothing is added. Between the two commands somebody else could still take the number. Later works of such a project begin there too, with `n`.

### Mixed states

Not everything that `ork setup` calls false stops somebody. A machine works when a repository is ready and the runner is on. There, only a refused token calls for a person.

| State | The window |
| --- | --- |
| It works, but git has no name | Nothing. The name is set in the repositories, and their tests ran with it. The setup says so. |
| It works, but socat, claude or the token is missing | The setup does not open by itself. The step is not open, but says what is wrong |
| It works, and Claude refuses the token | “Claude is logged out” stands over the works, and Enter leads to the step for the token |
| `gh` is missing or logged out, no repository uses it | Done after “Go on without GitHub”, or when a repository is ready. “Log in” stays there |
| `gh` is logged out, and a ready repository opens pull requests | The step says which one needs it. It is no more than that, because `gh` says the same when GitHub does not answer |
| The runner is off, but had been on, or ork has had work | Off on purpose: the setup does not open. When works wait, “ork itself has stopped” stands over them, and Enter turns it on; Ctrl+K has it too |
| The runner is off, and the setup was open when the window was closed | The setup opens again at the runner |
| Claude Code was updated, the runner is on | Done. The step says that ork tests its sandbox again first |
| Claude Code was updated, the runner is off | Open when the page is opened, and its words say that the test comes first |
| The runner belongs to another ork | The step names it and offers no key. It has a line for a terminal that stops that runner and then removes its unit, but only when the window has read a unit file that starts that very ork: the name has a tag that the window cannot know, and a wrong one would remove the runner of this ork. Else it says in words what to do. When it is on, it counts as on |
| Little free memory or disk | A note at the first step, not a step to do: it changes from hour to hour. The runner step names the limits before anything runs: the ones of this ork when the snapshot has them, else the ones that ork begins with |
| A need that this window does not know | Shown with the name, the text and the commands of ork, and it holds up the first step until the user says “Go on all the same” |
| Something of the system is missing, and the user went on all the same | A note at the first step. The window keeps the names of what was missing, so another one opens the step again |
| An ork without a snapshot that this window can read | The page of ork itself opens by itself, once. It says how this ork gets newer: a git checkout gets the lines of `docs/setup.md`, with the unit of its runner when a unit file names it; else the page offers the ork of the package. A wrapper does not say which ork it starts, so there the usual places decide |
| An ork without `ork setup`, but with a snapshot | The normal window. The setup says whose ork it is and that it is too old |

`no-kde-blur/` stands in for the crate `wayland-protocols-plasma`, so that no code made from an LGPL file of KDE is in the program; its `src/lib.rs` says when it can go.

Crates beside `gpui-kit`: `serde` and `serde_json` read the answers, `jiff` knows local time, `rustix` ends a hanging ork together with what a wrapper started, which std cannot, and `async-signal` hears that the session ends. All five are in the tree of `gpui-kit` anyway, so they add nothing to the lock file.

## What the window before this one had

Until 0.8 the window was a list with a score. These things went with it:

| It had | Now |
| --- | --- |
| “Go on without a word” for a question | Not there. A question gets an answer, or the work ends; `ork loop resume` still does it |
| “Read ork again now” and “Look again” for the works | Not there. The snapshot is read every 2 s, also after a failure; only `ork setup` can be asked again |
| The age of the last good data when ork does not answer | The trouble stands in the headline, without the age. The clock goes on, and the works stand as they were |
| The last 7 days as a list, and the money of yesterday and of the week | The bars of two weeks |
| A filter of the list by repository | `f` finds numbers, titles, code, commands and words, not repositories |
| How often a work went red, as a number | Only on the page of a work, step by step (Ctrl+I) |
| How many places are taken, always in sight | Not said. Rows and the headline show what runs and what waits |
| A line for `ork issue <number>` on an empty day | `n` |
| A question before old words go to a new stop | The words are offered in the field, and only Enter sends them |
| A list of commands under Ctrl+K | The page of ork itself. What acts on a work has its key beside the work |
| Tab through the setup, the mouse over the score for a title | Arrows and the mouse in the setup; each row has its title |

## Visual language

1. **Type.** Iosevka Curly Slab for code, times and money, Literata for words. Both under the Open Font License, in `assets/fonts` with their licences.
2. **Weight is proof.** A line of code gets heavier with each test, check and review that it survives, as a string and as letters.
3. **Yellow** only for what was written just now. **Red** only for something that really failed or ended.
4. **Paper**, the one bright field, only for what needs you.
5. **The hand** is a bump in the line of now: Enter and the arrows act there.
6. **A frame** is only around a key. Every key that is drawn can be clicked and works.
7. **Nothing moves** without a reason, and nothing makes a row change its place while you read.

`look.rs` has the numbers.

## Keys

`?` shows them in the window, and `keys.rs` has the whole table: every key in every state, with a reason where it does nothing.

| Key | Does |
| --- | --- |
| `→` `x` `w` | prepare yes, no, your own words. `x` also takes a work out of the queue, and puts an ended one away |
| `1` to `9` | choose an answer, a step of the pause, or what becomes of an ended work |
| Enter | do what is prepared; else go in |
| `←` | take back what is prepared, or what was done in the last 8 s |
| Esc | back. It never changes what the agents do |
| `↑` `↓` | choose; in a work: scroll |
| `p`, Shift+`p` | pause or stop all, or only the chosen work |
| `n` | new work |
| `f` `d` `t` | find, the day and then two weeks, go to a time |
| PgUp, PgDn, Space | the event before and after; play |
| Ctrl+I | what a work was told, its steps, its addresses |
| Ctrl+K | ork itself: login, runner, projects, colours |
| Ctrl+T | dark or light |
| Ctrl+Q | quit |

## Package

`package/` makes a `.deb`, a `.rpm` and a `.tar.gz` for the release. The version is that of the file `VERSION` at the top; the one in `Cargo.toml` stays 0.0.0. The page of Ctrl+K names it, and `orkestra-desktop --version` prints it.

| File | Does |
| --- | --- |
| `ubuntu.sh` | in a fresh container of ubuntu:22.04: fetches Rust and nfpm, checks their SHA-256, builds the program with the painter of `blood/out` at hand and calls `build.sh` |
| `build.sh` | makes the three files from a finished program and the results of `blood/build.sh` |
| `nfpm.yaml` | name, contents and dependencies of the `.deb` and the `.rpm` |
| `licences.py` | collects the licences of the crates in the program, and of the parts in Blood, into `licenses/`; `licences/` has the texts of the few crates that are published without one |
| `install` | goes into the `.tar.gz`: installs into `~/.local`, updates, removes |
| `try.sh` | in a fresh container of any of the systems: installs, starts and removes the `package` of that system or the `archive`, and asks its `ork-read` for a `hello` |

The same as in the release, from the top of the repository. The first line needs a newer system than the container is, so it runs before:

    blood/build.sh
    podman run --rm --security-opt label=disable -v "$PWD:/src:ro" -v /var/tmp/out:/out ubuntu:22.04 /src/desktop/package/ubuntu.sh /out
    podman run --rm --security-opt label=disable -v "$PWD:/src:ro" -v /var/tmp/out:/out:ro debian:12 /src/desktop/package/try.sh /out package

The container is old on purpose: a program needs the glibc it was built with, or a newer one. `build.sh` reads that version from the program and writes it into the dependencies. A window also needs a Vulkan driver, which the program loads by itself, so `ldd` does not name it. The packages recommend that of Mesa, which can draw without a graphics card; a machine with a driver of its own can do without. All three forms have the same folder: the program, `ork/` with ork but without its tests and with the reader in `cli/bin`, and `licenses/`. The packages also have the link `/usr/bin/orkestra-desktop`; the archive makes none, because `~/.local/bin` is not always on PATH. For a new Rust, change `rust-toolchain.toml` and the name and sum in `ubuntu.sh` together; a test compares them.

`package/orkestra.svg` is the icon: the double bar at the end of a piece. The names `orkestra.svg` and `orkestra.desktop` follow from the app id in `main.rs`.

A new crate whose licence is not on the list in `licences.py`, or that comes without its text, ends the build with its name; `desktop.yml` runs the same for each pull request. Before you add a licence to the list, see that it fits with the LICENSE of the repository: no GPL, no AGPL.

## Tests

`package/licences.py` needs the texts in `blood/out/licences`, so run `blood/build.sh` before it.

`cargo test` needs no ork and no screen: `tests/fake-ork.sh` plays ork. For the setup, `tests/fake-setup.sh` is an ork that remembers what it was told, and `src/walk.rs` goes with it from a bare machine to a runner that is on, and through the mixed states. One test holds the words of this fake ork against the ones in `cli/`. The files in `tests/fixtures` are real answers of `ork snapshot` with every text replaced, and two of `ork setup`: a new machine and one where all is done.

The feature `drive` lets a script press keys in the real window:

    cargo build --features drive
    printf 'wait 500\nkey d\nquit\n' |
      GPUI_KIT_DRIVER=stdin GPUI_KIT_DRIVER_SIZE=1180x760 target/debug/orkestra-desktop

Its `screenshot` command does not work on Linux; take pictures with a tool of the desktop. Leave the feature out of normal builds: with it, a process of the same user can control the window.
