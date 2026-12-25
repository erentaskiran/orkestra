#!/usr/bin/env python3
"""Writes the licences of the Rust crates that are in the program, made from Cargo.lock and the sources of the crates.

  licences.py FOLDER   third-party.txt: every crate with its licence, then each text once; and rust-library.html

Needs cargo and rustc of the build. A crate whose licence is not in KNOWN, or whose licence text cannot be found, ends this with
its name. A text is looked for in the crate, then, for Apache-2.0, in the one that comes with Rust, then in crates of the same
repository, then in licences/<crate>.txt beside this file: the text of its repository, for crates that are published without it."""
import json
import os
import re
import subprocess
import sys

TARGET = "x86_64-unknown-linux-gnu"
CRATES_IO = "registry+https://github.com/rust-lang/crates.io-index"
HERE = os.path.dirname(os.path.abspath(__file__))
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
NOTES = {
    "wayland-protocols-plasma": "The crate makes its code from the protocol files of KDE. The program uses blur.xml: copyright 2015 Martin "
                                "Gräßlin, 2015 Marco Martin, LGPL-2.1-or-later. It is open whether the code made from it falls under the LGPL too. The crate has the file "
                                "unchanged, at the source above.",
}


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


def linked():
    """The crates in the program: not those that only build it, test it or belong to another system."""
    tree = run("cargo", "tree", "--locked", "--target", TARGET, "-e", "normal,no-proc-macro", "--prefix", "none", "-f", "{p}")
    names = {tuple(line.split()[:2]) for line in tree.splitlines() if line}
    data = json.loads(run("cargo", "metadata", "--locked", "--format-version", "1", "--filter-platform", TARGET))
    crates = [dict(p, folder=os.path.dirname(p["manifest_path"])) for p in data["packages"]
              if (p["name"], "v" + p["version"]) in names and p["id"] not in data["workspace_members"]]
    if len(crates) != len(names) - 1:
        raise SystemExit(f"licences.py: cargo tree names {len(names) - 1} crates and cargo metadata {len(crates)} of them")
    for crate in crates:
        if crate["source"] != CRATES_IO:
            raise SystemExit(f"licences.py: {crate['name']} {crate['version']} is not from crates.io: say here where its source is")
    return sorted(crates, key=lambda c: (c["name"].lower(), c["version"]))


def document(crates, apache):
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
        if crate["name"] in NOTES:
            rows[-1] += f"\n    note: {NOTES[crate['name']]}"
    line = "=" * 78
    head = (f"The program orkestra-desktop contains these {len(rows)} Rust crates, unchanged. Where a licence offers a choice with OR,\n"
            "it is used under the licences whose texts are named. The texts follow after the list, each once.\n"
            "The library of Rust itself is in rust-library.html, the fonts in OFL-*.txt.")
    return "\n\n".join([head, *rows, *(f"{line}\nText {n}\n{line}\n\n{t}" for n, t in enumerate(texts, 1))]) + "\n"


def main(argv):
    if len(argv) != 1:
        raise SystemExit(__doc__)
    rust = os.path.join(run("rustc", "--print", "sysroot").strip(), "share", "doc", "rust")
    text = document(linked(), read(os.path.join(rust, "licenses", "Apache-2.0.txt")))
    library = read(os.path.join(rust, "COPYRIGHT-library.html"))
    os.makedirs(argv[0], exist_ok=True)
    for name, content in (("third-party.txt", text), ("rust-library.html", library)):
        with open(os.path.join(argv[0], name), "w", encoding="utf-8") as f:
            f.write(content)


if __name__ == "__main__":
    main(sys.argv[1:])
