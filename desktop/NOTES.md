# ork, the desktop window

A GPUI window for Linux. It shows what the loops of ork do, and lets you answer what they ask. All it knows comes from `ork` commands: it opens no database and no file of ork, and starts no other program.

## Run

    cd desktop
    cargo run --release

Needs Rust 1.95 or newer. `rust-toolchain.toml` picks 1.101.0 when cargo comes from rustup. To build it needs the headers of wayland, xkbcommon and xkbcommon-x11. It runs on Wayland and X11.

It needs an ork that has `ork snapshot` with the `spans` of each loop, and `ork loop answer`; it says so when ork is older. It looks for ork in this order:

1. `ORK_PROGRAM`, the path of `ork` or of `ork.py`
2. `ork` on `PATH`
3. `~/.local/bin/ork`, `/usr/local/bin/ork`, `~/.local/share/orkestra-src`, and the checkout that `~/.claude/skills/orkestra` leads to

`ORK_STATE` and the other variables of ork go on to ork as they are. To try actions, give it a copy of the state, never the real one.

The window keeps one file: `orkestra-desktop/window.json` below `XDG_STATE_HOME`, else below `~/.local/state`. It holds the theme and the answers that you have not sent, apart for each `ORK_STATE`. Only you can read it. It is written whole or not at all, and a broken one counts as empty. Of two windows that are open at once, the last to write wins.

## How it is built

| File | Does |
| --- | --- |
| `wire.rs` | the only place that knows the JSON of ork, its command lines and its words for things |
| `ork.rs` | finds ork, runs it, ends a read after 15 s with all that it started, and says in plain words what went wrong |
| `feed.rs` | decides when to read what; keeps the last good answer |
| `act.rs` | drafts, actions, and what came of them |
| `keep.rs` | the file with the drafts and the theme |
| `model.rs` | what the window shows, without a word about the format |
| `desk.rs` | the window's state; starts the reads and actions that the two above decide on |
| the others | drawing |

- **Reads.** One at a time: `ork snapshot` every 2 s while the window can be seen, every 30 s while it cannot, and less often after each failure. The chosen work is read in detail only when it changed. The last 7 days are read once a minute, because they cost ork more; when that fails, the window says that it shows only today, and tries again after 15 s.
- **No answer.** The last good data stay, with their age, and time stands still in them.
- **Actions.** One at a time, never ended by the window. An answer and a resume carry the `since` that was read, so ork refuses them when the work moved on. A text stays until ork has it or its work has ended, also when the window is closed, and also the part that was written during a send. When ork stopped again in the meantime, the text must be confirmed for the new stop. Only the button "Yes, cancel it" cancels.
- **No clear end.** When ork dies or fails during an answer, it may have the text all the same. The window says so. It takes the text as received once the notes of the loop hold it once more than before.
- **Not known.** ork does not write down what an agent does at this moment, what a finished change is good for, or what an answer would lead to. The window does not guess. A wait has the name that ork noted; it can hold hours in which the runner was off, and the window says so for long ones.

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
12. **The score** opens on the work of today, at least 2 and at most 6 hours of it, so that a wait of a day does not press the work of minutes into nothing. Move it or zoom out for the rest.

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
| ctrl-k | commands, also pause, resume and cancel |
| ctrl-q | quit |

The upper edge of the score can be dragged.

## Package

`package/` makes a `.deb`, a `.rpm` and a `.tar.gz` for the release. The version is that of the file `VERSION` at the top; the one in `Cargo.toml` stays 0.0.0. The status line shows it when ork has another one, and `orkestra-desktop --version` prints it.

| File | Does |
| --- | --- |
| `ubuntu.sh` | in a fresh container of ubuntu:22.04: fetches Rust and nfpm, checks their SHA-256, builds the program and calls `build.sh` |
| `build.sh` | makes the three files from a finished program |
| `nfpm.yaml` | name, contents and dependencies of the `.deb` and the `.rpm` |
| `licences.py` | collects the licences of the crates in the program into `licenses/`; `licences/` has the texts of the few crates that are published without one |
| `install` | goes into the `.tar.gz`: installs into `~/.local`, updates, removes |
| `try.sh` | in a fresh container of any of the systems: installs, starts and removes the `package` of that system or the `archive` |

The same as in the release, from the top of the repository:

    podman run --rm --security-opt label=disable -v "$PWD:/src:ro" -v /var/tmp/out:/out ubuntu:22.04 /src/desktop/package/ubuntu.sh /out
    podman run --rm --security-opt label=disable -v "$PWD:/src:ro" -v /var/tmp/out:/out:ro debian:12 /src/desktop/package/try.sh /out package

The container is old on purpose: a program needs the glibc it was built with, or a newer one. `build.sh` reads that version from the program and writes it into the dependencies. A window also needs a Vulkan driver, which the program loads by itself, so `ldd` does not name it. The packages recommend that of Mesa, which can draw without a graphics card; a machine with a driver of its own can do without. All three forms have the same folder: the program, `ork/` with ork but without its tests, and `licenses/`. For a new Rust, change `rust-toolchain.toml` and the name and sum in `ubuntu.sh` together; a test compares them.

`package/orkestra.svg` is the icon: the double bar at the end of a piece, as the score shows it for finished work. The names `orkestra.svg` and `orkestra.desktop` follow from the app id in `main.rs`.

A new crate whose licence is not on the list in `licences.py`, or that comes without its text, ends the build with its name; `desktop.yml` runs the same for each pull request. Before you add a licence to the list, see that it fits with the LICENSE of the repository: no GPL, no AGPL.

## Tests

`cargo test` needs no ork and no screen: `tests/fake-ork.sh` plays ork. The files in `tests/fixtures` are real answers of `ork snapshot` with every text replaced.

The feature `drive` lets a script press keys in the real window:

    cargo build --features drive
    printf 'wait 500\nkey j\nquit\n' |
      GPUI_KIT_DRIVER=stdin GPUI_KIT_DRIVER_SIZE=1180x760 target/debug/orkestra-desktop

Its `screenshot` command does not work on Linux; take pictures with a tool of the desktop. Leave the feature out of normal builds: with it, a process of the same user can control the window.
