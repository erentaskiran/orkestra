# Repository layout

Each product has a folder of its own with its code and its tests. `cli/` is the command, `desktop/` the window, `blood/` its fast parts.

```text
orkestra/
├── cli/                      the ork command and ork loop: Python, standard library only
│   ├── ork.py                the entry: starts orkloop/cli.py
│   ├── orkloop/              all code of ork and ork loop; __init__.py says what each module owns
│   │   ├── cli.py            the ork command: parsers and exit codes
│   │   ├── attempt/          one try at a task: worktree, verify, review, land, reconcile, cleanup
│   │   ├── brief/            brief-check and dispatch
│   │   ├── claims/           issues and tasks that rounds propose
│   │   ├── forge/            GitHub and Gitea
│   │   ├── guards/           checks of diffs, test reports, and proofs
│   │   ├── loop/             queue, phases, runner tick, waits, admission, daily copy
│   │   ├── plan/             jobs, tasks, notes, specs, status
│   │   ├── round/            one agent round: prompt, settings, launch, result
│   │   ├── sandbox/          bwrap isolation and the runner --check probes
│   │   ├── state/            ork.db, settings, integrity check
│   │   └── step/             work between rounds: start, commit, verify, trial, sync, land
│   ├── references/           what the code reads
│   │   ├── loop-roles.md     role instructions for ork loop rounds (orkestra-loop-v1)
│   │   ├── agent-events/     rules and made-up test data of the live agent events (docs/events.md)
│   │   └── loop-schemas/     JSON schemas for loop round results and CLI JSON output
│   └── tests/                stdlib test suite: cli/tests/<folder>/test_<module>.py for cli/orkloop/<folder>/<module>.py
│       ├── harness.py        what the test files share; cost.json limits ork calls and new processes per class
│       ├── bin/ & doubles/   fakes of claude, systemd, and bwrap, and the tests of these fakes
│       ├── repo/ & scripts/  rules about the tree and the docs, tests of tools/, the hook and install.sh
│       └── live/             release scenarios on a real host (run.sh)
├── desktop/                  the window, in Rust; NOTES.md says how it is built
│   ├── src/ & tests/         its code and tests
│   └── package/              .deb, .rpm and .tar.gz: contents, menu entry, icon, build and trial in containers
├── blood/                    the fast parts of the window, in Blood; README.md says how they are built
│   ├── reader/ & painter/    ork-read, which turns session files into events, and the library that draws the time view
│   ├── join/                 the Rust crate around the painter
│   └── tests/                tests of ork-read, and the answers it has to give
├── skills/                   optional skills for chat agents
│   ├── orkestra/
│   │   ├── SKILL.md          interactive orchestrator skill (/orkestra)
│   │   ├── references/
│   │   │   ├── protocol.md      plans, model routing, briefs, message formats, specs, loops (orkestra-v4)
│   │   │   ├── modes.md         interactive modes (cowork, plan, full send, night) and short commands
│   │   │   ├── worker-rules.md  contract every interactive worker reads first
│   │   │   └── harnesses.md     harness integration for the interactive skill
│   │   └── scripts/
│   │       ├── ork.py        link to scripts/ork.py
│   │       ├── overlap.sh    verifies parallel briefs declare disjoint files
│   │       └── snap.sh       working-tree snapshot helper
│   └── orkestra-setup/
│       └── SKILL.md          interactive setup skill (/orkestra-setup)
├── tools/                    for people who work on this repository
│   ├── junit_unittest.py     test runner: one process per file or class, shards, JUnit report
│   ├── ratchet.py            runs ruff at a base commit and now, names what got worse
│   ├── check_comments.py     fails on comment lines in the code
│   ├── check_code.py         checks of our own for the Python code, each for a defect we had
│   └── version.py            VERSION and CHANGELOG.md checks, version bump, release notes
├── docs/                     the manual
├── install.sh                requirement checker and symlink installer
├── ruff.toml                 lint rules for ruff
├── .githooks/pre-commit      the quick checks: before a commit, and in ork loop
├── VERSION & CHANGELOG.md    semantic version and release notes
└── .github/                  CI (Python 3.10–3.14), version check on pull requests, automatic releases
```

`cli/orkloop/__init__.py` has one line for every module. [CONTRIBUTING.md](../CONTRIBUTING.md) says where a change belongs.

## Old places

Installs from before this layout name other paths, and `git pull` does not change them. These files keep them working, and `cli/tests/repo/test_old_places.py` holds them:

| Old place | What names it |
|---|---|
| `scripts/ork.py` runs `cli/ork.py` | aliases, wrappers, hooks, systemd units, credential helpers for Gitea |
| `SKILL.md`, `references`, `scripts/overlap.sh` (links) | a skill link that leads to the top of the checkout |
| `orkestra-setup` (link) | the link of the setup skill |
| `tests` (link) | proofs of promises in ork.db, which are commands such as `python3 -I tests/plan/test_recheck.py Issue432Recheck` |
