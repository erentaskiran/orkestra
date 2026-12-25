# ork, a desktop window: design study

A real GPUI window with made-up work of a small web shop. It talks to nothing: no ork, no database, no network.

## Visual language

1. **Type.** Atkinson Hyperlegible Next for text, its Mono for ids, paths and program output. Both under the Open Font License, in `assets/fonts` with their licences. Times and money use the text face with figures of equal width.
2. **Sizes.** 11 marks on the score, 12 times and money, 13 everything, 15 what you read, 17 the question or what happens now, 21 the title. Weights 400, 500, 600.
3. **Space.** A unit of 4. One line at 288 px runs down the whole window: names on its left, time on its right.
4. **Ground.** Graphite and paper, both with a trace of green. Dark is the default. The page is one step apart from the list and the score.
5. **One accent, the blue pencil** with which a conductor marks a score. It only says "this needs you".
6. **Red** only for a check that really failed.
7. **Stages** differ by shade and by height. Full height: an agent thinks and costs money. Low: tests run. A line: waiting for CI or for its turn. The double bar at the end: merged.
8. **Your time** is a solid blue block while it still waits, and an outline once you have answered.
9. **No boxes.** Order comes from type, space and hairlines. A selection is a filled row. Corners are square, but for the one button.
10. **Motion** only where something changed: a row glows for a second after your answer, and running work grows.

## Run

    cd desktop
    cargo run --release

Needs Rust 1.95 or newer. `rust-toolchain.toml` picks 1.101.0 when cargo comes from rustup. It is a Linux app, for Wayland and X11, and needs the headers of wayland, xkbcommon and xkbcommon-x11 to build.

## Keys

| Key | Does |
| --- | --- |
| `j` `k`, down, up | next, previous work |
| `1` to `9` | choose an answer; the last number is your own words |
| enter | next question, then send |
| `/` | filter by title or `#number`; enter opens the first, esc clears |
| esc | leave a field, then show the day as a whole |
| `h` `l`, left, right | move the score in time, once it is zoomed |
| `+` `-` | zoom the score; also pinch, or ctrl and scroll |
| `0` | the whole day again |
| ctrl-k | commands |
| **`t`** | **dark or light** |
| **`s`** | **busy or all quiet** (also resets the made-up data) |

The upper edge of the score can be dragged.

## Pictures

The feature `drive` lets a script press keys in the real window and take pictures of it:

    cargo build --release --features drive
    printf 'wait 500\nkey j\nscreenshot /tmp/ork.png\nquit\n' |
      GPUI_KIT_DRIVER=stdin GPUI_KIT_DRIVER_SIZE=1180x760 target/release/orkestra-desktop

Leave it out of normal builds: with it, a process of the same user can control the window.
