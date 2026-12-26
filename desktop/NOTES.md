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

The window keeps one file: `orkestra-desktop/window.json` below `XDG_STATE_HOME`, else below `~/.local/state`. It holds the theme and, apart for each `ORK_STATE`, the answers that you have not sent and how far the setup is: whether it was open, whether ork was seen to be set up, whether you go on without GitHub, and the name of the job that the window made. Only you can read it. It is written whole or not at all, and a broken one counts as empty. Of two windows that are open at once, the last to write wins.

## How it is built

| File | Does |
| --- | --- |
| `wire.rs` | the only place that knows the JSON of ork, its command lines and its words for things |
| `ork.rs` | finds ork, runs it, ends a read after 15 s with all that it started, and says in plain words what went wrong |
| `feed.rs` | decides when to read what; keeps the last good answer |
| `act.rs` | drafts, actions, and what came of them |
| `keep.rs` | the file with the drafts, the theme and how far the setup is |
| `machine.rs` | what `ork setup` says about this machine, and which steps are done, wrong or open |
| `guide.rs` | the setup: when it opens and closes, what runs, what came of it |
| `making.rs` | the commands that make a folder ready for ork, and how a half made job is taken up |
| `secret.rs` | a text that does not print itself, and the guard on the memory |
| `setup.rs` | starts what the three above decide on; the fields |
| `setup_page.rs`, `setup_steps.rs` | drawing the setup |
| `lack.rs` | why ork begins no step, in words, and what can be done about it |
| `model.rs` | what the window shows, without a word about the format |
| `desk.rs` | the window's state; starts the reads and actions that the two above decide on |
| the others | drawing |

- **Reads.** One at a time: `ork snapshot` every 2 s while the window can be seen, every 30 s while it cannot, and less often after each failure. The chosen work is read in detail only when it changed. The last 7 days are read once a minute, because they cost ork more; when that fails, the window says that it shows only today, and tries again after 15 s.
- **No answer.** The last good data stay, with their age, and time stands still in them.
- **Actions.** One at a time, never ended by the window. An answer and a resume carry the `since` that was read, so ork refuses them when the work moved on. A text stays until ork has it or its work has ended, also when the window is closed, and also the part that was written during a send. When ork stopped again in the meantime, the text must be confirmed for the new stop. Only the button "Yes, cancel it" cancels.
- **No clear end.** When ork dies or fails during an answer, it may have the text all the same. The window says so. It takes the text as received once the notes of the loop hold it once more than before.
- **Not known.** ork does not write down what an agent does at this moment, what a finished change is good for, or what an answer would lead to. The window does not guess. Why a work does not begin its next step is in two places. `held` at the top of the snapshot is what the runner found when it last looked, with the time since when it has held work back; a work in the queue has only that. After 5 minutes of it the window stops to say that all is quiet and shows what can be done; while the runner is off, that it has to be turned on first. The note of a waiting work itself says what was short once, but not when: ork makes one piece of several waits in a row, with the start of the first and the reason of the last. So the window gives a note without a time, and never counts the 5 minutes from it. An ork without `held` does not say why a work in the queue does not start, and then the window does not either. A wait has the name that ork noted; it can hold hours in which the runner was off, and the window says so for long ones.

## Setup

Someone who has only this window gets from here to the first work. The screen opens by itself when ork is not there or was never brought to work, and closes by itself when ork has work. Everybody else finds it with ctrl-k. What is true is always what `ork setup` says; it is read at the start, when you come back to the window, after each action, and once a minute while the screen is open. It can take 2 minutes when programs hang, and nothing waits for it.

- **ork.** When there is none and the package of this window has one, `ork install` runs from there, without a question. It refuses when another ork is on the machine; the window then says which, and how to use that one. Nothing of the user is replaced. When the package has a newer ork than the one that this window installed, a line offers the update; a user's own ork is never updated. `--anyway` is only ever said after the user was refused and then said yes to a question, for that one time: only when the refusal of ork names it, for the installation as for an update. An update that was refused and closed is not offered again until the runner has another owner or the window starts anew.
- **Commands for the system** are shown with a button that copies them. The window runs none. Each has to work in a terminal that was open before: a program below the home has its full path with ~, because `~/.local/bin` is on no PATH until the next login when an installation has just made it.
- **Token.** It goes from a masked field to the stdin of `ork token` and nowhere else. The type `Secret` prints as `[hidden]`, and what ork says is searched for it before it is shown. While the field is there, the process is not dumpable: no other program of the user can read its memory, and a crash writes none to disk. Copies in freed memory can stay until the window closes, and the clipboard has the token too, which the row says.
- **Closing the window.** `ork token`, `ork gh-login` and the making of a repository end with it, as a group, first as with ctrl-c. `ork install` and `ork service` go on: they write into a file without a name, not into a pipe that would break. After that the next start finds the true state.
- **Repository.** `plan-new`, `plan-set`, `plan-move` and `preflight`, each harmless when it ran before. A job that a cut off try left is taken up again: by its folder, or by its name and title when it has no folder yet.

### Mixed states

Not everything that `ork setup` calls false stops somebody. A machine works when a repository is ready and the runner is on. There, only a refused token calls for a person.

| State | The window |
| --- | --- |
| It works, but git has no name | Nothing. The name is set in the repositories, and their tests ran with it. The setup says so. |
| It works, but socat, claude or the token is missing | The setup does not open by itself. The step is not open, but says what is wrong, with a button |
| It works, and Claude refuses the token | A blue line above the normal window leads to the step for the token |
| `gh` is missing or logged out, no repository uses it | Done after “Go on without GitHub”, or when a repository is ready. “Log in” stays there |
| `gh` is logged out, and a ready repository opens pull requests | The step says which one needs it. It is no more than that, because `gh` says the same when GitHub does not answer |
| The runner is off, but had been on, or ork has had work | Off on purpose: the setup does not open. The status line says that nothing goes on, and ctrl-k has “Turn the runner on…” |
| The runner is off, and the setup was open when the window was closed | The setup opens again at the runner |
| Claude Code was updated, the runner is on | Done. The step says that ork tests its sandbox again first |
| Claude Code was updated, the runner is off | Open when the screen is opened, and the button says that the test comes first |
| The runner belongs to another ork | The step names it and offers no button. It has a line for a terminal that stops that runner and then removes its unit, but only when the window has read a unit file that starts that very ork: the name has a tag that the window cannot know, and a wrong one would remove the runner of this ork. Else it says in words what to do. When it is on, it counts as on |
| Little free memory or disk | A note at the first step, not a step to do: it changes from hour to hour. The runner step names the limits before anything runs: the ones of this ork when the snapshot has them, else the ones that ork begins with |
| A need that this window does not know | Shown with the name, the text and the commands of ork, and it holds up the first step until the user says “Go on all the same” |
| Something of the system is missing, and the user went on all the same | A note at the first step. The window keeps the names of what was missing, so another one opens the step again |
| An ork without `ork setup`, but with a snapshot | The normal window. The setup says whose ork it is and that it is too old |

`no-kde-blur/` stands in for the crate `wayland-protocols-plasma`, so that no code made from an LGPL file of KDE is in the program; its `src/lib.rs` says when it can go.

Crates beside `gpui-kit`: `serde` and `serde_json` read the answers, `jiff` knows local time, `rustix` ends a hanging ork together with what a wrapper started, which std cannot. All four are in the tree of `gpui-kit` anyway, so they add nothing to the lock file.

## Visual language

1. **Type.** Atkinson Hyperlegible Next for text, its Mono for ids. Both under the Open Font License, in `assets/fonts` with their licences. Times and money use the text face with figures of equal width.
2. **Sizes.** 11 marks on the score, 12 times and money, 13 everything, 15 what you read, 17 why it stopped or what happens now, 21 the title. Weights 400, 500, 600.
3. **Space.** A unit of 4. One line at 288 px runs down the whole window: names and numbers on its left, time on its right.
4. **Ground.** Graphite and paper, both with a trace of green. Dark is the default. The page is one step apart from the list and the score.
5. **One accent, the blue pencil** with which a conductor marks a score. It only says "this needs you".
6. **Red** only for something that really ended red.
7. **Stages** differ by shade and by height. Full height: an agent thinks and costs money. Low: tests or the merge run. A line: a wait. The double bar at the end: done.
8. **Your time** is a solid blue block while it still waits, and an outline once you have answered.
9. **No boxes.** Order comes from type, space and hairlines. A selection is a filled row. Corners are square, but for buttons. The one frame is the field you write in.
10. **Motion** only where something changed: a row glows for a second after your action, and running work grows.
11. **A title stands once.** The list has the titles. The score has numbers, times and cost, and shows a title under the mouse.
12. **The setup** has the names of its steps left of the line at 288 px and what there is to do right of it. Only one step is wide, and only it has the blue: a square, and one button for the thing that it waits for. What came of a command stands at the top of the fields when those are many, so that a small window shows it. The double bar marks a step that is done. The one-time code of GitHub is set in 34, because it is read here and typed elsewhere.
13. **A question** that cannot be taken back has its yes and no at the left, in a row below it, away from the button that asked. A yes counts from 0.6 s after the question, and the second half of a double click never does. `src/yes.rs` proves it with the places of the buttons.
14. **The score** opens on the work of today, at least 2 and at most 6 hours of it, so that a wait of a day does not press the work of minutes into nothing. Move it or zoom out for the rest.
15. **The bar of the window** is only there when the desktop leaves it to the window (`src/bar.rs`). It has the ground of the list, a hairline below, and the buttons that the desktop offers, on the side where it has them. The size of the page comes from `bar::room`, never from the window: that one includes the shadow.

## Keys

| Key | Does |
| --- | --- |
| `j` `k`, down, up | next, previous work |
| enter | write an answer to the chosen work |
| ctrl-enter | send it |
| `/` | filter by title, repository, `L12` or `#34`; enter opens the first, esc clears |
| esc | leave a question or a field, then show the day as a whole |
| `d` | today, or the last 7 days |
| `h` `l`, left, right | move the score in time |
| `+` `-` | zoom the score; also pinch, or ctrl and scroll |
| `0` | the usual part of the score again |
| `r` | read ork again now |
| `t` | dark or light |
| ctrl-k | commands, also pause, resume and cancel, the setup, the token, and the runner on and off |
| ctrl-q | quit |

The upper edge of the score can be dragged.

In the setup, tab goes through the open step first, then to the buttons of the finished ones and “Close”. While a command runs, “Cancel” comes first. Enter does what the button says, esc leaves a field and then the setup, and `r` and `t` do the same as above.

## Package

`package/` makes a `.deb`, a `.rpm` and a `.tar.gz` for the release. The version is that of the file `VERSION` at the top; the one in `Cargo.toml` stays 0.0.0. The status line shows it when ork has another one, and `orkestra-desktop --version` prints it.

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

The container is old on purpose: a program needs the glibc it was built with, or a newer one. `build.sh` reads that version from the program and writes it into the dependencies. A window also needs a Vulkan driver, which the program loads by itself, so `ldd` does not name it. The packages recommend that of Mesa, which can draw without a graphics card; a machine with a driver of its own can do without. All three forms have the same folder: the program, `ork/` with ork but without its tests and with the reader in `cli/bin`, and `licenses/`. For a new Rust, change `rust-toolchain.toml` and the name and sum in `ubuntu.sh` together; a test compares them.

`package/orkestra.svg` is the icon: the double bar at the end of a piece, as the score shows it for finished work. The names `orkestra.svg` and `orkestra.desktop` follow from the app id in `main.rs`.

A new crate whose licence is not on the list in `licences.py`, or that comes without its text, ends the build with its name; `desktop.yml` runs the same for each pull request. Before you add a licence to the list, see that it fits with the LICENSE of the repository: no GPL, no AGPL.

## Tests

`package/licences.py` needs the texts in `blood/out/licences`, so run `blood/build.sh` before it.

`cargo test` needs no ork and no screen: `tests/fake-ork.sh` plays ork. For the setup, `tests/fake-setup.sh` is an ork that remembers what it was told, and `src/walk.rs` goes with it from a bare machine to a runner that is on, and through the mixed states. One test holds the words of this fake ork against the ones in `cli/`. The files in `tests/fixtures` are real answers of `ork snapshot` with every text replaced, and two of `ork setup`: a new machine and one where all is done.

The feature `drive` lets a script press keys in the real window:

    cargo build --features drive
    printf 'wait 500\nkey j\nquit\n' |
      GPUI_KIT_DRIVER=stdin GPUI_KIT_DRIVER_SIZE=1180x760 target/debug/orkestra-desktop

Its `screenshot` command does not work on Linux; take pictures with a tool of the desktop. Leave the feature out of normal builds: with it, a process of the same user can control the window.
