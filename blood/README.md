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
    python3 -I blood/tests/test_forms.py
    python3 -I blood/tests/test_passwords.py
    python3 -I blood/tests/test_generated.py
    python3 -I blood/tests/test_cut.py
    python3 -I blood/tests/test_rules.py
    python3 -I blood/tests/test_page.py
    python3 -I blood/tests/test_build.py
    cd blood/join && ORK_PAINT_DIR="$PWD/../out" cargo test

Needs Linux on x86-64, `curl`, `tar`, Clang 16 or newer, and Rust for the last line. The compiler and the C library go to `blood/cache`, the results to `blood/out`; `build.sh OUT CACHE` takes other folders. Nothing else on the machine changes. The build runs the unit tests first. Each build unpacks the checked files into a new folder `work.*` beside them; it deletes none, so delete old ones yourself.

The results run on every x86-64 processor. `ork-read` is static and needs no library of the system.

`.github/workflows/blood.yml` does the same on each change below `blood/` and keeps the results as the artifact `orkestra-blood`. A system with an older Clang, such as Ubuntu 22.04, can link that `liborkpaint.a`: give its folder as `ORK_PAINT_DIR`. An artifact does not keep file modes, so `ork-read` needs `chmod +x` again.

## `ork-read`

`ork-read follow` looks at its files until stdin closes, `ork-read once` reads what is there, and `ork-read sum` counts. It takes orders on stdin:

```text
{"do":"rules", ...rules.json, "exact":["each secret that ork knows"]}
{"do":"open","u":"L1/u2","path":"/a/session.jsonl","from":0,"mark":null,"cli":"claude"}
```

`ork watch` and `ork replay` start it. [Live agent events](../docs/events.md) is its contract: the orders, the events, what is hidden and what still shows. It works within 64 MB of memory.

These files give the answers, so that no one has to guess:

| File in `tests/` | Holds |
| --- | --- |
| `sessions/<case>/` | a made-up session file, and in `events.jsonl` every line that comes of it |
| `texts.json` | texts with secrets, and ordinary ones that have to stay |
| `commands.json` | commands that are closed, ones that are open, and known limits |
| `rule_cases.json` | for each entry of `rules.json` a case that is wrong without it |
| `secrets.json` | made-up secrets in parts, so that no token stands whole in a file |

In `sessions/`, `{{name}}` stands for the secret of that name and `{{x*300}}` for 300 letters x. In `events.jsonl` the checksum of the rules is 0, because each new rule changes it. `test_forms.py` and `test_passwords.py` make more texts, the second with random passwords. `test_generated.py` does so in the forms of a reviewer. `test_cut.py` ends the texts of all of them at each letter. `SEED`, `SEEDS` and `COUNT` choose other and more passwords.

A new entry in `rules.json` needs a case in `rule_cases.json`: `test_rules.py` takes each entry away once and fails when nothing goes wrong. `test_page.py` reads the limits from `docs/events.md` and tries them on the reader.

A change of the rules or the format changes these answers and `docs/events.md` on purpose, in the same commit. `cli/tests/repo/test_agent_events.py` compares the two and needs no reader.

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
