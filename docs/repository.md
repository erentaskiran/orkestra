# Repository layout

```text
orkestra/
├── scripts/
│   ├── ork.py                the entry: starts orkloop/cli.py (stdlib)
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
│   ├── junit_unittest.py     test runner: one process per file or class, shards, JUnit report
│   ├── ratchet.py            runs ruff at a base commit and now, names what got worse
│   ├── check_comments.py     fails on comment lines in the code
│   ├── check_code.py         checks of our own for scripts/, each for a defect we had
│   ├── overlap.sh            verifies parallel briefs declare disjoint files
│   ├── snap.sh               working-tree snapshot helper
│   └── version.py            VERSION and CHANGELOG.md checks, version bump, release notes
├── references/
│   ├── loop-roles.md         role instructions for ork loop rounds (orkestra-loop-v1)
│   ├── loop-schemas/         JSON schemas for loop round results and CLI JSON output
│   ├── protocol.md           plans, model routing, briefs, message formats, specs, loops (orkestra-v4)
│   ├── modes.md              interactive modes (cowork, plan, full send, night) and short commands
│   ├── worker-rules.md       contract every interactive worker reads first
│   └── harnesses.md          harness integration for the interactive skill
├── SKILL.md                  optional interactive orchestrator skill (/orkestra)
├── orkestra-setup/
│   └── SKILL.md              interactive setup skill (/orkestra-setup)
├── tests/                    stdlib test suite: tests/<folder>/test_<module>.py for scripts/orkloop/<folder>/<module>.py
│   ├── harness.py            what the test files share; cost.json limits ork calls and new processes per class
│   ├── bin/ & doubles/       fakes of claude, systemd, and bwrap, and the tests of these fakes
│   ├── repo/ & scripts/      rules about the tree and the docs, tests of the helper scripts
│   └── live/                 release scenarios on a real host (run.sh)
├── install.sh                requirement checker and symlink installer
├── ruff.toml                 lint rules for ruff
├── .githooks/pre-commit      the quick checks: before a commit, and in ork loop
├── VERSION & CHANGELOG.md    semantic version and release notes
└── .github/                  CI (Python 3.10–3.14), version check on pull requests, automatic releases
```

`scripts/orkloop/__init__.py` has one line for every module. [CONTRIBUTING.md](../CONTRIBUTING.md) says where a change belongs.
