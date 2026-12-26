#!/usr/bin/env python3
"""Writes the licences of the Rust crates that are in the program, made from Cargo.lock and the sources of the crates.

  licences.py FOLDER [BLOOD]   third-party.txt: every crate with its licence, then each text once; rust-library.html; and the texts
                               for the parts written in Blood, from the folder BLOOD, else from blood/out/licences

Needs cargo and rustc of the build. A crate whose licence is not in KNOWN, or whose licence text cannot be found, ends this with
its name. A text is looked for in the crate, then, for Apache-2.0, in the one that comes with Rust, then in crates of the same
repository, then in licences/<crate>.txt beside this file: the text of its repository, for crates that are published without it."""
import json
import os
import re
import shutil
import subprocess
import sys

TARGET = "x86_64-unknown-linux-gnu"
CRATES_IO = "registry+https://github.com/rust-lang/crates.io-index"
HERE = os.path.dirname(os.path.abspath(__file__))
BLOOD = os.path.join(os.path.dirname(os.path.dirname(HERE)), "blood")
JOIN = os.path.join(BLOOD, "join")
BLOOD_TEXTS = ("blood.txt", "blood-third-party.md", "musl.txt", "unicode.txt")
KNOWN = {
    "0BSD": "Permission to use, copy, modify, and/or distribute this software",
    "Apache-2.0": "Apache License Version 2.0",
    "BSD-2-Clause": "Redistribution and use in source and binary forms",
    "BSD-3-Clause": "Redistribution and use in source and binary forms",
    "BSL-1.0": "Boost Software License",
    "CC0-1.0": "CC0 1.0 Universal",
    "ISC": "Permission to use, copy, modify, and/or distribute this software",
    "MIT": "Permission is hereby granted, free of charge",
    "MPL-2.0": "Mozilla Public License Version 2.0",
    "Unicode-3.0": "UNICODE LICENSE V3",
    "Unlicense": "This is free and unencumbered software released into the public domain",
    "Zlib": "This software is provided 'as-is', without any express or implied warranty",
}
NAMES = re.compile(r"(licen[cs]e|copying|copyright|notice|unlicense|patents|ftl\.txt)", re.I)
NOT_NAMES = re.compile(r"gpl|\.(rs|svg|py)$", re.I)
NOT_FOLDERS = re.compile(r"tests?$|.*-tests$|examples$|benches$|fuzz$|target$")


def holds(expression, true):
    """Whether an SPDX expression holds when exactly the licences in `true` do. "/" is the old way to write OR."""
    expression = re.sub(r"\s+WITH\s+[\w.-]+", "", expression.replace("/", " OR "))
    words = re.findall(r"[()]|[\w.+-]+", expression)
    python = [w.lower() if w in ("AND", "OR", "(", ")") else str(w in true) for w in words]
    return bool(words) and bool(eval(" ".join(python), {"__builtins__": {}}))


def flat(text):
    return " ".join(text.split())


def found(texts):
    joined = " ".join(flat(t) for t in texts).lower()
    return {name for name, phrase in KNOWN.items() if phrase.lower() in joined}


def read(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read().strip("\n")


def own_texts(folder):
    texts = []
    for where, folders, names in os.walk(folder):
        folders[:] = sorted(f for f in folders if not NOT_FOLDERS.match(f))
        texts += [read(os.path.join(where, n)) for n in sorted(names) if NAMES.search(n) and not NOT_NAMES.search(n)]
    return texts


def texts_of(crate, crates, apache, beside=os.path.join(HERE, "licences")):
    """The licence texts of a crate, or a SystemExit that says what is wrong with it."""
    name, licence = f"{crate['name']} {crate['version']}", crate["license"] or ""
    if not holds(licence, KNOWN):
        raise SystemExit(f"licences.py: {name} has the licence {licence!r}, which is not on the list KNOWN")
    texts = own_texts(crate["folder"])
    if holds(licence, found(texts)):
        return texts
    if holds(licence, found(texts) | {"Apache-2.0"}):
        return [*texts, apache]
    for other in crates:
        if other is not crate and crate["repository"] and other["repository"] == crate["repository"]:
            more = own_texts(other["folder"])
            if holds(licence, found(more)):
                return texts + more
    path = os.path.join(beside, crate["name"] + ".txt")
    if os.path.isfile(path) and holds(licence, found([read(path)])):
        return [*texts, read(path)]
    raise SystemExit(f"licences.py: {name} ({licence}) comes without its licence text: put that of {crate['repository']} into {path}")


def run(*command):
    return subprocess.run(command, cwd=os.path.dirname(HERE), check=True, stdout=subprocess.PIPE, encoding="utf-8", errors="replace").stdout


def is_own(crate, window):
    """Whether a crate is of this repository: below the window, or the one that joins the painter to it."""
    folder = os.path.realpath(crate["folder"])
    return crate["source"] is None and ((folder + os.sep).startswith(os.path.realpath(window) + os.sep) or folder == os.path.realpath(JOIN))


def linked():
    """(crates of others, names of our own) in the program: not what only builds it, tests it or belongs to another system."""
    tree = run("cargo", "tree", "--locked", "--target", TARGET, "-e", "normal,no-proc-macro", "--prefix", "none", "-f", "{p}")
    names = {tuple(line.split()[:2]) for line in tree.splitlines() if line}
    data = json.loads(run("cargo", "metadata", "--locked", "--format-version", "1", "--filter-platform", TARGET))
    crates = [dict(p, folder=os.path.dirname(p["manifest_path"])) for p in data["packages"]
              if (p["name"], "v" + p["version"]) in names]
    if len(crates) != len(names):
        raise SystemExit(f"licences.py: cargo tree names {len(names)} crates and cargo metadata {len(crates)} of them")
    own = [c for c in crates if is_own(c, data["workspace_root"])]
    crates = [c for c in crates if c not in own]
    for crate in crates:
        if crate["source"] != CRATES_IO:
            raise SystemExit(f"licences.py: {crate['name']} {crate['version']} is not from crates.io: say here where its source is")
    return sorted(crates, key=lambda c: (c["name"].lower(), c["version"])), sorted(f"{c['name']} {c['version']} ({c['description']})" for c in own)


def document(crates, own, apache):
    numbers, texts, rows = {}, [], []
    for crate in crates:
        mine = []
        for text in texts_of(crate, crates, apache):
            if flat(text) not in numbers:
                numbers[flat(text)] = len(numbers) + 1
                texts.append(text)
            mine.append(numbers[flat(text)])
        rows.append(f"{crate['name']} {crate['version']}\n    licence: {crate['license']}\n    texts: {', '.join(map(str, sorted(set(mine))))}\n"
                    f"    source: https://static.crates.io/crates/{crate['name']}/{crate['name']}-{crate['version']}.crate")
        if crate["authors"]:
            rows[-1] += f"\n    authors: {', '.join(crate['authors'])}"
    line = "=" * 78
    head = (f"The program orkestra-desktop contains these {len(rows)} Rust crates, unchanged. Where a licence offers a choice with OR,\n"
            "it is used under the licences whose texts are named. The texts follow after the list, each once.\n"
            "Of orkestra itself, under LICENSE:\n  " + "\n  ".join(own) + "\n"
            "The library of Rust itself is in rust-library.html, the fonts in OFL-*.txt.\n"
            "ork-read, and the painter where ork-hot stands above, are written in Blood. What comes with them from others, the library\n"
            "of Blood, the C library musl and tables of Unicode, is in " + ", ".join(BLOOD_TEXTS) + ".")
    return "\n\n".join([head, *rows, *(f"{line}\nText {n}\n{line}\n\n{t}" for n, t in enumerate(texts, 1))]) + "\n"


def main(argv):
    if len(argv) not in (1, 2):
        raise SystemExit(__doc__)
    blood = argv[1] if len(argv) == 2 else os.path.join(BLOOD, "out", "licences")
    missing = [name for name in BLOOD_TEXTS if not os.path.isfile(os.path.join(blood, name))]
    if missing:
        raise SystemExit(f"licences.py: no {', '.join(missing)} in {blood}: run blood/build.sh first")
    rust = os.path.join(run("rustc", "--print", "sysroot").strip(), "share", "doc", "rust")
    text = document(*linked(), read(os.path.join(rust, "licenses", "Apache-2.0.txt")))
    library = read(os.path.join(rust, "COPYRIGHT-library.html"))
    os.makedirs(argv[0], exist_ok=True)
    for name, content in (("third-party.txt", text), ("rust-library.html", library)):
        with open(os.path.join(argv[0], name), "w", encoding="utf-8") as f:
            f.write(content)
    for name in BLOOD_TEXTS:
        shutil.copyfile(os.path.join(blood, name), os.path.join(argv[0], name))


if __name__ == "__main__":
    main(sys.argv[1:])
