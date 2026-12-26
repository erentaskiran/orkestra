# The parts in Blood

Two parts of the desktop window have to be fast, so they are written in [Blood](https://github.com/anomalyco/blood):

- **`ork-read`**, a program. It reads the session files of the agents and writes events: what an agent says, calls and gets back. It hides secrets before anything leaves it.
- **The painter**, a static library. It draws the time view of many loops into the pixels of the window.

The packages of the window and the archive of a release bring `ork-read`; the window does not use the painter yet.

| Folder or file | Holds |
| --- | --- |
| `reader/` | `ork-read`, with its unit tests |
| `painter/` | the painter, with its unit tests |
| `join/` | the Rust crate `ork-hot`: the only code that may call the painter |
| `rules.json` | what counts as a secret; whoever starts `ork-read` sends it these rules |
| `tests/` | tests of the finished `ork-read`, and the answers it has to give |
| `pins`, `build.sh` | the compiler and the C library with their SHA-256, and the build |
| `package.sh` | puts the finished `ork-read` into a package |
| `licences/` | the licence text of the C library, whose package has none |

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

You need this only to change the code here, or to give a checkout of ork its reader; the archive of a release brings `ork-read`.

Needs Linux on x86-64, `curl`, `tar`, Clang 16 or newer (the packages `clang` and `lld`; `clang-16` beside an older one is enough), and Rust for the last line. The compiler and the C library go to `~/.cache/orkestra/blood` (below `$XDG_CACHE_HOME` when that is set), the results to `blood/out`; `build.sh OUT CACHE` takes other folders. The cache has to be outside of the checkout: Blood refuses one inside. Nothing else on the machine changes. The build runs the unit tests first. Each build unpacks the checked files into a new folder `work.*` beside them; it deletes none, so delete old ones yourself.

The results run on every x86-64 processor. `ork-read` is static and needs no library of the system.

`.github/workflows/blood.yml` does the same on each change below `blood/` and keeps the results as the artifact `orkestra-blood`. A system with an older Clang, such as Ubuntu 22.04, can link that `liborkpaint.a`: give its folder as `ORK_PAINT_DIR`. An artifact does not keep file modes, so `ork-read` needs `chmod +x` again.

## In a package

`package.sh FOLDER` checks the results of the build and puts three files into the folder: `ork-read`, `ork-read.rules.json` (a copy of `rules.json`) and `ork-read.licences.txt`. In a package and in the archive of a release that folder is `cli/bin` of ork. A checkout has none: there ork takes `blood/out`. `python3 -I blood/tests/hello.py FOLDER` starts the packed reader and looks for its `hello`.

`ork install` copies the files with the rest. When the version is there already, it compares them with the package and repairs what is missing or different.

`blood.yml` builds once for each run of `desktop.yml`, `desktop-package.yml` and `release.yml`, and they take its artifact.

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

## Where the pinned files are kept

The addresses in `pins` are those of Blood and Alpine Linux, and Alpine deletes old packages. So a release of this repository, `blood-files-1`, keeps the same files under the same names. `build.sh` asks there first and then at the address in `pins`. The SHA-256 is that of `pins` at both, and a file with another one is not used.

For a new pin, make a new release. Its tag has no version, so `release.yml` and `ork` do not take it for one:

1. Load the files from the addresses in `pins` and check them: `sha256sum -c` with the sums there.
2. See that their licences let us pass them on. Blood brings its texts in the archive. The packages of Alpine have none, so add `blood/licences/musl.txt` to the release.
3. `gh release create blood-files-2 --latest=false --title "Files for the build of blood/" --notes "The pinned files of blood/pins, unchanged." <files>`. Never change the files of an older release: older commits need them.
4. Put the new tag into `ours` in `build.sh`.

`BLOOD_FILES` names another https address to ask instead of our release, in the workflow as a variable of the repository.

## Licences

`blood/out/licences` holds the texts for the compiler's library, the C library and the Unicode tables. A package with one of the two parts needs them; `package.sh` and `desktop/package/licences.py` take them along. `reader/unicode.blood` is made from Unicode data by `reader/unicode.py`.
