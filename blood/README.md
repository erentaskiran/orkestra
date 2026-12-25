# The parts in Blood

Two parts of the desktop window have to be fast, so they are written in [Blood](https://github.com/anomalyco/blood):

- **`ork-read`**, a program. It reads the session files of the agents and writes events: what an agent says, calls and gets back. It hides secrets before anything leaves it.
- **The painter**, a static library. It draws the time view of many loops into the pixels of the window.

Neither is in a package yet.

| Folder or file | Holds |
| --- | --- |
| `reader/` | `ork-read`, with its unit tests |
| `painter/` | the painter, with its unit tests |
| `join/` | the Rust crate `ork-hot`: the only code that may call the painter |
| `rules.json` | what counts as a secret; whoever starts `ork-read` sends it these rules |
| `tests/` | tests of the finished `ork-read`, and the answers it has to give |
| `pins`, `build.sh` | the compiler and the C library with their SHA-256, and the build |

## Build

    blood/build.sh
    python3 -I blood/tests/test_reader.py
    cd blood/join && ORK_PAINT_DIR="$PWD/../out" cargo test

Needs Linux on x86-64, `curl`, `tar`, Clang 16 or newer, and Rust for the last line. The compiler and the C library go to `blood/cache`, the results to `blood/out`; `build.sh OUT CACHE` takes other folders. Nothing else on the machine changes. The build runs the unit tests first.

The results run on every x86-64 processor. `ork-read` is static and needs no library of the system.

`.github/workflows/blood.yml` does the same on each change below `blood/` and keeps the results as the artifact `orkestra-blood`. A system with an older Clang, such as Ubuntu 22.04, can link that `liborkpaint.a`: give its folder as `ORK_PAINT_DIR`. An artifact does not keep file modes, so `ork-read` needs `chmod +x` again.

## `ork-read`

`ork-read follow` looks at its files every 250 ms until stdin closes. `ork-read once` reads what is there. `ork-read sum` gives one line of numbers for each file.

It takes orders on stdin, one JSON object per line. The first must be the rules:

```text
{"do":"rules", ...rules.json, "exact":["each secret that ork knows"]}
{"do":"open","u":"L1/u2","path":"/a/session.jsonl","from":0,"mark":null,"cli":"claude"}
{"do":"pass","e":{"k":"unit","u":"L1/u2"}}
{"do":"close","u":"L1/u2"}
```

- The first line on stdout is `hello`, with the CRC-32 of the rules order, whose `exact` counts as empty. Compare it, so that no other rules are at work. `tests/events.jsonl` shows every kind of event.
- `at` in an event is `<u>:<from>:<mark>`. Give these two to `open` to go on behind that event.
- `pass` sends an event of the caller through the same hiding.
- An order or a rule that it does not know ends it with exit code 1 and a line on stderr that holds no content. A broken line in a file becomes a `gap` event.
- It opens plain files only, no links, and works within 64 MB of memory.

### Secrets

The rule hides first and cuts after. It hides known secrets, keys, tokens by their shape, values behind names such as `password`, `--token word`, `sshpass -p word`, passwords in addresses, mail addresses and the home folder. The output of a command that shows the environment or reads a place for secrets never leaves.

`tests/texts.json` and `tests/commands.json` say what has to come of each text and command. They are the contract: a change of the rule changes them on purpose, in the same commit.

No rule finds everything. These still show: a password of plain words without a name or flag beside it, 40 hex letters (they look like a commit), a secret written in pieces, a variable that is printed by its own name such as `echo $X`, and the output of a script that an earlier step wrote.

## The painter

`join/src/paint.rs` has the layouts. `Painter::rows` paints the rows that a slice of pixels holds, so several threads can each paint their part of one picture:

```rust
let painter = Painter::new()?;
pixels.chunks_mut(rows * stride).enumerate().for_each(|(i, part)| {
    let view = View { first_row: (i * rows) as u32, ..view };
    painter.rows(part, view, &scene).unwrap();
});
```

- A colour is `0xAARRGGBB`: the bytes B, G, R, A.
- The ticks of a lane are sorted by `at`, and `longest` is its longest tick. Otherwise ticks are missing from the picture.
- All memory and all threads belong to the caller. The painter keeps nothing between two calls.
- `View` and `Scene` errors mean that nothing was painted. After a `Trap`, a fault in the painter that ended only this call, keep the last picture.
- A new layout or meaning needs a new `ABI` number in `painter.blood` and `paint.rs`.

## Change the pin

Blood changes often and keeps no old behaviour, so the compiler is pinned and a newer one is a change of its own:

1. Put the address and the SHA-256 of its release into `pins`, and its version into `workspace.blood`.
2. Read `UPGRADE.md` of that release and repair what it names.
3. Run everything under [Build](#build).

Only the newest release of Blood gets security fixes, so look at its releases now and then.

The addresses in `pins` are those of Blood and Alpine Linux, and Alpine deletes old packages. To load the same files from another place, put them there under the same names and set `BLOOD_FILES` to its https address, for the workflow as a variable of the repository. The SHA-256 is checked either way.

## Licences

`blood/out/licences` holds the texts for the compiler's library, the C library and the Unicode tables. A package with one of the two parts needs them. `reader/unicode.blood` is made from Unicode data by `reader/unicode.py`.
