#!/usr/bin/env python3
"""Version bumps and release notes for orkestra, from VERSION and CHANGELOG.md.

A release pull request bumps VERSION relative to the version on its base branch
and writes its CHANGELOG.md section; every other pull request leaves VERSION and
CHANGELOG.md alone. `pr` is the check for both. The CI workflow `version.yml` is
to run `pr` once the workflow is switched by a separate hand change; until then
it runs `apply` on the PR branch and `check` on every PR. `release.yml` runs
`notes` when a new version reaches main.

  python3 scripts/version.py level --base 0.1.0 [--label minor]
      the bump level: a major/minor/patch label wins; otherwise minor when the
      unreleased changes have an Added, Changed or Removed section, else patch
  python3 scripts/version.py apply --base 0.1.0 [--label minor] [--date YYYY-MM-DD]
      write VERSION and move the Unreleased entries into a "## [x.y.z] - date"
      section (or rename the section this PR already added); idempotent
  python3 scripts/version.py check --base 0.1.0
      exit 1 unless VERSION is above base and CHANGELOG.md has a non-empty section for it
  python3 scripts/version.py pr --base 0.1.0
      the check for any pull request, writes nothing: VERSION equal to base passes
      (no bump, no CHANGELOG.md change); above base passes only with a non-empty
      CHANGELOG.md section for it; below base exits 1
  python3 scripts/version.py notes 0.2.0
      print that version's CHANGELOG.md section (the release notes)

Run from the repository root. Python 3.10+, stdlib only.
"""
import argparse
import datetime
import re
import sys

REPO_URL = "https://github.com/erentaskiran/orkestra"
HEADING = re.compile(r"^## \[([^\]]+)\](.*)$", re.M)
LEVELS = ("patch", "minor", "major")


def parse(v):
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", v.strip())
    if not m:
        raise SystemExit(f"not a version: {v!r}")
    return tuple(int(x) for x in m.groups())


def bump(v, level):
    major, minor, patch = parse(v)
    if level == "major":
        return f"{major + 1}.0.0"
    if level == "minor":
        return f"{major}.{minor + 1}.0"
    return f"{major}.{minor}.{patch + 1}"


def sections(text):
    """[(name, start of heading, start of body, end of body)] for every "## [...]" section."""
    hs = list(HEADING.finditer(text))
    links = re.search(r"^\[[^\]]+\]: ", text, re.M)
    end_all = links.start() if links else len(text)
    out = []
    for i, h in enumerate(hs):
        end = hs[i + 1].start() if i + 1 < len(hs) else end_all
        out.append((h.group(1), h.start(), h.end(), end))
    return out


def body(text, name):
    for n, _, b, e in sections(text):
        if n == name:
            return text[b:e].strip()
    return None


def ours(text, base, base_text):
    """Version sections this PR added: not in the base branch's CHANGELOG.md (same heading
    and body), or, without it, numbered above the base version."""
    if base_text is not None:
        theirs = {(n, base_text[b:e].strip()) for n, _, b, e in sections(base_text)}
        return [x for x in sections(text) if re.fullmatch(r"\d+\.\d+\.\d+", x[0])
                and (x[0], text[x[2]:x[3]].strip()) not in theirs]
    return [x for x in sections(text) if re.fullmatch(r"\d+\.\d+\.\d+", x[0]) and parse(x[0]) > parse(base)]


def level(base, label, text, base_text=None):
    if label in LEVELS:
        return label
    pending = body(text, "Unreleased") or ""
    for n, _, b, e in ours(text, base, base_text):
        pending += "\n" + text[b:e]
    return "minor" if re.search(r"^### (Added|Changed|Removed)\b", pending, re.M) else "patch"


def apply(base, label, date, base_text=None, path="CHANGELOG.md", vpath="VERSION"):
    with open(path) as f:
        text = f.read()
    new = bump(base, level(base, label, text, base_text))
    mine = ours(text, base, base_text)
    if mine:
        name, start, b, _ = mine[0]
        text = text[:start] + f"## [{new}] - {date}" + text[b:]
        if base_text is None or f"\n[{name}]: " not in base_text:
            text = re.sub(rf"^\[{re.escape(name)}\]: .*\n", "", text, flags=re.M)
    else:
        un = [s for s in sections(text) if s[0] == "Unreleased"]
        if not un or not text[un[0][2]:un[0][3]].strip():
            raise SystemExit("CHANGELOG.md has no entries under ## [Unreleased]: describe this change there first")
        _, start, b, e = un[0]
        moved = text[b:e].strip("\n")
        text = text[:start] + f"## [Unreleased]\n\n## [{new}] - {date}\n\n{moved}\n\n" + text[e:].lstrip("\n")
    text = re.sub(r"^\[Unreleased\]: .*$", f"[Unreleased]: {REPO_URL}/compare/v{new}...HEAD", text, flags=re.M)
    if base_text is not None and f"\n[{new}]: " in text and f"\n[{new}]: " not in base_text:
        text = re.sub(rf"^\[{re.escape(new)}\]: .*\n", "", text, flags=re.M)
    link = f"[{new}]: {REPO_URL}/compare/v{base}...v{new}\n"
    if f"[{new}]: " not in text:
        text = re.sub(r"^(\[Unreleased\]: .*\n)", r"\1" + link.replace("\\", "\\\\"), text, flags=re.M)
    with open(path, "w") as f:
        f.write(text)
    with open(vpath, "w") as f:
        f.write(new + "\n")
    return new


def check(base, path="CHANGELOG.md", vpath="VERSION"):
    with open(vpath) as f:
        v = f.read().strip()
    with open(path) as f:
        text = f.read()
    problems = []
    if parse(v) <= parse(base):
        problems.append(f"VERSION {v} is not above the base branch's {base}: every PR bumps it "
                        f"(python3 scripts/version.py apply --base {base})")
    elif not body(text, v):
        problems.append(f"CHANGELOG.md has no non-empty '## [{v}] - YYYY-MM-DD' section")
    if problems:
        raise SystemExit("\n".join(problems))
    print(f"version {base} -> {v} ok")


def pr(base, path="CHANGELOG.md", vpath="VERSION"):
    with open(vpath) as f:
        v = f.read().strip()
    if parse(v) == parse(base):
        print(f"version {v} unchanged from the base branch ok")
        return
    if parse(v) < parse(base):
        raise SystemExit(f"VERSION {v} is below the base branch's {base}")
    check(base, path, vpath)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    s = p.add_subparsers(dest="cmd", required=True)
    for name in ("level", "apply", "check"):
        x = s.add_parser(name)
        x.add_argument("--base", required=True)
        if name != "check":
            x.add_argument("--label", default="", help="major, minor or patch; anything else is ignored")
        if name == "apply":
            x.add_argument("--date", default=datetime.date.today().isoformat())
        if name != "check":
            x.add_argument("--base-changelog", help="the base branch's CHANGELOG.md, to tell this PR's sections apart")
    x = s.add_parser("pr")
    x.add_argument("--base", required=True)
    x = s.add_parser("notes")
    x.add_argument("version")
    a = p.parse_args(argv)
    base_text = None
    if getattr(a, "base_changelog", None):
        with open(a.base_changelog) as f:
            base_text = f.read()
    if a.cmd == "level":
        with open("CHANGELOG.md") as f:
            print(level(a.base, a.label, f.read(), base_text))
    elif a.cmd == "apply":
        print(apply(a.base, a.label, a.date, base_text))
    elif a.cmd == "check":
        check(a.base)
    elif a.cmd == "pr":
        pr(a.base)
    else:
        with open("CHANGELOG.md") as f:
            notes = body(f.read(), a.version)
        if not notes:
            raise SystemExit(f"no CHANGELOG.md section for {a.version}")
        print(notes)
    return 0


if __name__ == "__main__":
    sys.exit(main())
