# Specs and promises

A **promise** is one outcome that a repository owes its users: something a user would miss if it stopped working. A **spec** holds the promises of one repository.

Use a spec when

- several tasks or jobs build one outcome;
- an outcome must still hold after later changes;
- you want to see what is still owed.

For a single fix or a small feature you do not need one: the task's `ACCEPT` command is enough.

## Example

This goes on with the job from the [quick start](../README.md#quick-start).

```bash
ork spec new LOGIN --repo ~/code/myapp --title "Login protection"
ork spec add LOGIN "Login returns 429 after 5 failed attempts" --why "Blocks brute-force attempts"
ork spec show LOGIN            # prints the approval code on its last line
ork spec approve LOGIN CODE    # put that code here; a promise counts only after approval
ork spec gaps ~/code/myapp     # LOGIN-1 has no task yet, so this exits 1

# The brief carries the promise and its proof word for word
cat > ~/login-limit.md <<'EOF'
ROLE: implement
TASK: The login endpoint returns 429 after 5 failed attempts.
PROMISES:
- LOGIN-1 Login returns 429 after 5 failed attempts PROOF: pytest -q tests/test_login_limit.py
EDIT: src/login.py
CREATE: tests/test_login_counter.py, tests/test_login_limit.py
ACCEPT: pytest -q tests/test_login_counter.py
EOF
ork task-add rate-limit 2 --title "Limit failed logins" --brief ~/login-limit.md \
  --accept "pytest -q tests/test_login_counter.py" \
  --covers "LOGIN-1=pytest -q tests/test_login_limit.py"
ork brief-check rate-limit 2   # ACCEPT and the proof must fail on the base
ork spec show LOGIN            # LOGIN-1 is now "queued: rate-limit T2"
```

- `EDIT` names files that exist in your repository. A task that only creates files still needs the line `EDIT: none`.
- When an earlier task creates such a file, `ork brief-check` passes only after that task has merged.
- `--covers` also takes two words instead of a command: `LOGIN-1=part`, when the task only prepares the promise, and `LOGIN-1=manual`, when only a person can judge it.
- `ork spec gaps` lists every promise that is not done, queued or in work, and exits `1` when there is one.

## When a promise is `built`

Its task has merged, and its proof command

1. failed on the base (`ork brief-check`);
2. passed on the finished change (`ork verify`);
3. passed on the result of the merge: in the trial of `ork land`, or in `ork reconcile` at the merge commit.

The proof runs alone in a fresh worktree, after the setup command.

## Later merges

A `built` promise is checked again after later merges, not before them. The runner runs these proofs at the newest base when no loop needs the place. Without the runner, run `ork spec recheck <repo>`.

A promise that fails there is shown as `broken`, and `ork spec gaps` lists it.

To stop such a merge beforehand, put every proof test into the `SUITE` of every job of the repository, and keep it out of the `EDIT` lines of other tasks. `ork brief-check` warns when it is in one.

The [protocol](../skills/orkestra/references/protocol.md#8-specs-and-promises) has the whole life of a promise, `ork spec drop`, `ork spec accept` and `ork spec keep`, and the `PROMISES` lines of a brief.
