# ork loop: tasks

Implements `requirements.md`, `design.md`, `verification.md` (revision 5). Built as orkestra job `ork-loop`.

## How it lands

- Integration branch `ork-loop` (from `main` f7542fc). Every task is a PR into `ork-loop`; `version.yml` and
  `release.yml` only fire for `main`, so tasks do not release. One final PR `ork-loop` → `main` releases v1.
- Each task's ACCEPT runs the named `V-` checks: `python3 -I tests/test_loop.py -v <Class>`. The suite is
  `python3 -I tests/test_ork.py && python3 -I tests/test_loop.py && python3 -I tests/test_version.py`.
- `ork.py` and `tests/test_loop.py` are single files, so tasks touching them form one serial chain. Only
  separate files (doubles, `references/loop-*`, CI yaml) run beside it.
- Every task keeps `tests/test_ork.py` green and adds a `CHANGELOG.md` `## [Unreleased]` line.
- Open decisions OD1–OD8 use the spec defaults until the user decides (`loop.max_rounds` 3).

## Milestones

Only M0's tasks are registered up front; later milestones are split when they become ready, using what the
pilot taught about brief size.

### M0 · Test plumbing (pilot)
- **T1** Test doubles and SIM harness: `tests/bin/claude` (+ `fake_claude.py`), `fake_systemd_run.py`,
  `fake_systemctl.py`, `fake_loginctl.py`, `fake_timeout.py`, `fake_bwrap.py`; `tests/test_loop.py` with the
  `Sim` base class and self-tests of every double; CI runs `test_loop.py` (V-CI).

### M1 · Foundation (ork.py)
- Schema additions of design §2, WAL, task state `proposed` skipped by ready/dispatch (V-S5 wal part).
- Config: key table §13, levels P/J/T/S, `--loop k=v` on `plan-set`/`task-set`, `ork loop config` (V-C1, V-C2, V-C3).
- Phase machine §3 as a pure table + transition function (V-L1).
- `references/loop-roles.md`, `references/loop-schemas/*.json`, stdlib schema validator, prompt builder §5.1
  and context budget M5 (V-L3 unit part, V-S2, V-M5, V-M5b).

### M2 · Units and runner
- Wrapper §4, detached launch, collect, classification table, retry rules, `runner --once`, enqueue/start/queue
  priority, pause/resume/drain/cancel (V-Q1, V-Q3, V-Q3b, V-Q4, V-Q6, V-Q8, V-L2, V-L4, V-B3).
- Runner service `--units`, sd_notify, watchdog (V-Q2).

### M3 · Loop without TDD
- contract → green → commit → verify → review → proofs → acceptance → land → distill; judge and escalation;
  waits for merge (V-L5, V-L7, V-R1, V-R3, V-R4, V-R6, V-A1–A4, V-E1–E3, V-Q9, V-S1, V-S1b, V-S1c, V-Q3c, V-B4).

### M4 · TDD and anti-gaming
- red, baseline, redcheck, hidden tests, leak filter T11, protected files T5, canaries and environment hash T7,
  T12, property tests, mutation (V-T1–T5c, V-T7, V-T7c, V-T8–T11, V-L8).

### M5 · Isolation
- Settings generator §7.1, step and round bwrap argv §7.3/§7.6, git hardening §7.2, read-only checks
  (V-T6, V-T6b, V-S4, V-S4b, V-S6, V-L3b SIM part, V-S2b).

### M6 · Dossier and memory
- Render §9, outbox and post steps, hash check, lessons/reviewer proposals, sync (V-M1–M4, V-M6, V-M7, V-M9, V-O4).

### M7 · Claims
- Claim flow §10, claim-verify round, forge calls, redaction, task proposals (V-I1–I7b).

### M8 · Budget, admission, waits
- Spend, daily limits, provider waits, admission §7.4, slice limits, notifications (V-B1, V-B1b, V-B2, V-B3b,
  V-Q5, V-Q5b, V-Q7, V-O3).

### M9 · Checks, observability, release
- `runner --check` §7.5 (V-T6c), `ork loops --json` / `loop show --json` schemas (V-O1, V-O2), docs
  (`SKILL.md`, protocol `orkestra-loop-v1`), LIVE run §5 of verification, final PR to `main`.
