#!/usr/bin/env python3
"""Writes unicode.blood from the Unicode data of the Python that runs it: python3 -I unicode.py > unicode.blood"""
import unicodedata

CLASSES = (
    ("WORD", "Letters and numbers: `\\w` without the underscore.", str.isalnum),
    ("DIGIT", "Digits of every script.", str.isdigit),
    ("NAME_START", "First letter of a name in code.", str.isidentifier),
    ("NAME_NEXT", "Other letters of a name in code.", lambda c: ("a" + c).isidentifier()),
)


def changes(holds):
    out, on = [], False
    for c in range(0x80, 0x110001):
        now = c < 0x110000 and not 0xD800 <= c < 0xE000 and holds(chr(c))
        if now != on:
            out.append(c)
            on = now
    return out


print(f"""/// Made by unicode.py from Unicode {unicodedata.unidata_version}, under UNICODE-LICENSE.txt. Do not edit.
///
/// Each list holds the places from U+0080 on where the answer changes: an odd number of
/// entries up to a letter means yes.
namespace orkread""")
for name, text, holds in CLASSES:
    found = changes(holds)
    print(f"\n/// {text}\npriv const {name}: [u32; {len(found)}] = [")
    for i in range(0, len(found), 12):
        print("    " + ", ".join(map(str, found[i:i + 12])) + ",")
    print("]")
