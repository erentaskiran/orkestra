# Landing

`ork plan-set <job> --repo <path>` finds out how a job lands its work. `--landing pr`, `--landing gitea` or `--landing local` overrides that.

| Mode | Chosen when |
|---|---|
| `pr` | `origin` is on `github.com` and `gh` is logged in |
| `gitea` | another host answers `/api/v1/version` as Gitea |
| `local` | neither |

Every mode begins with a trial: ork merges the change onto the newest base in a throwaway worktree, and runs the setup command, the suite and the promise proofs there.

This page describes `ork land <attempt>`, the command you run by hand. Loops do the same checks in two steps, `trial` and `land`. `loop.trial_suite` counts only for loops.

Directly before the merge, ork reads the checks, the base, the pull request, the approval and the job's settings once more. When one of them changed since the trial, `ork land` does not merge, names what changed and exits `1`, or `3` when the attempt is no longer approved. Only a check that runs again is no failure: the pull request stays open and the exit code is `0`, as below. Nothing is lost. For a new trial on the newest base run `ork reconcile <job>` on GitHub, where the pull request is open already, and `ork land <attempt>` again on Gitea and for local landing. When the job has another base now, change the base of the job or of the pull request first. While the base moves during every trial, a landing by hand does not finish; loops take turns by themselves.

## GitHub (`pr`)

After the trial, `ork land` pushes the branch, opens the pull request and looks at its checks once.

- **A check is red, or the pull request goes into another base than the job's:** it refuses (exit `1`).
- **Checks are pending, or one from `loop.ci.expect` is missing:** the pull request stays open (`pr_open`). A loop tries again from `waiting:merge`; by hand, `ork reconcile` finishes it.
- **Someone merged the pull request into another branch:** the attempt is not merged and no task that comes after it starts. Once that merge commit is in the job's base too, run `git fetch origin` in the job's repository; then `ork reconcile` or `ork loop resume <L-id>` goes on. A squash or a rebase of the other branch does not bring it there. When the job belongs on the other branch, for example after a rename, `ork plan-set <job> --base <branch>` comes first.
- **All checks passed:** it merges exactly the commit it checked. It never asks GitHub for an auto-merge: when GitHub refuses the merge, `ork land` exits `1` with GitHub's reason and the pull request stays open. With a merge queue, ork reports the merge only when GitHub has done it.

The runner takes back by itself what could still merge a pull request without ork:

- An auto-merge that an older ork queued. One stays as long as the attempt is approved and ork has asked for the merge itself since.
- An auto-merge or a merge queue entry that ork left: once the attempt is no longer approved, for example after `ork loop cancel`, a review that blocks or a verify that fails. While the attempt stays approved, the entry stays too, because it is the only way such a branch merges, except in the next case.
- An auto-merge or a merge queue entry that ork left, when the loop then parks because the work may not be merged: a conflict (`conflict`), a red suite (`red-suite`), failed CI (`failed-ci`), a missing CI check (`ci-missing`) or five equal refusals of the merge (`refused-5-times`). `ork loop resume` calls the merge again. A merge that ork calls after the park, for example with `ork reconcile`, stays.

ork leaves alone an auto-merge or a queue entry that a person made on a pull request whose merge ork never asked for. When GitHub does not let ork take one back, or does not answer, you get one notification that names the pull request, and ork tries again about every hour, for seven days after its first try; then it stops without a further notification. A merge that GitHub finishes before the runner looks cannot be taken back; when the attempt was not approved, one notification says so.

## Gitea

`ork` talks to Gitea with Python's standard library. It opens the pull request, checks statuses and reviews itself, and merges only the commit it checked. It never uses Gitea's auto-merge, refuses `--squash`, and refuses a pull request that goes into another base than the job's.

### Set it up

Create `~/.config/orkestra/gitea.env`. It must belong to you and have mode `0600`, otherwise `ork` refuses to read it (exit `3`).

```dotenv
GITEA_URL=https://git.example.com
GITEA_USER=your-username
GITEA_TOKEN=your-personal-access-token
# Optional lists, separated by commas, both empty by default:
# GITEA_IGNORE_CHECKS=optional-check
# GITEA_REVIEWERS=reviewer1,reviewer2
```

```bash
chmod 600 ~/.config/orkestra/gitea.env
```

- `ork` never logs the token, never passes it in a command line and never writes it to a git config. It sends it only when the host of `GITEA_URL` is the host of `origin`.
- `ork plan-set` makes `ork.py git-credential` the credential helper for that host in the repository's local git config, so that fetch and push over HTTPS do not ask.

### When it merges

All of these must hold for the exact commit:

- at least one status that is not ignored is there;
- every status that is not ignored is `success`;
- every name in `loop.ci.expect` has a status;
- every user in `GITEA_REVIEWERS` has reviewed it.

`ork pr <attempt>` shows statuses and reviews. With `--wait` it polls until they are settled, for at most `--timeout` seconds (default `3600`). Then run `ork land <attempt>` again: it repeats the trial on the newest base and merges, without a second pull request. `ork reconcile` records Gitea pull requests that someone merged or closed elsewhere.

## A person merges (`loop.merge_by=person`)

With `loop.merge_by=person` ([default `ork`](configuration.md#who-merges)) a loop on GitHub or Gitea opens the pull request and looks at its checks, reviews and trial as usual. Until these allow a merge nothing changes: the limits and parks of every loop hold. Where ork would merge, it does not, and `ork reconcile` does not either. The pull request is then ready.

- **What it tells.** One notification with the number of the pull request when it is ready. One reminder when it is still open `notify.wait_hours` later, and the loop sends no more. [`ork issue watch`](operations.md) can name the pull request once more when runs that only you can move on fill its places and an issue waits.
- **What it leaves alone.** From then on the loop only watches. When the base moves or a check turns red, it runs no trial, no rerun, no sync and no round, and pushes nothing. It does not park while the pull request is open, however long that takes: `loop.merge_wait_max_h` does not count, and a look that fails changes nothing.
- **How often it looks.** About every 10 minutes, never less than 5 or more than 60 minutes apart while the runner ticks and admission lets the look start.
- **After a merge.** The attempt is merged, the loop ends as after its own merge, and the tasks that come after it start. This also holds when you added commits on top, for example with **Update branch**, and when the branch is deleted.
- **After a close.** The loop parks (`pr-closed`), the attempt is kept, one notification says that the pull request was closed, and ork opens no other one. A pull request that you open again is not watched, and its merge does not count.
- **After a merge that does not count** (into another base than the job's, or with a head that lacks the verified commits, as after an update by rebase): the loop parks (`merge-not-counted`), no task after it starts, and one notification says why. When the other base reaches the job's base later, resume the loop.

A merge or a close before the pull request is ready counts the same way. A job with local landing has no pull request and merges as before.

## Local (`local`)

After the trial, `ork` makes the merge commit with `git merge --no-ff` in a temporary worktree, where your git hooks run. It then only fast-forwards your checkout, and with it the local base branch, to that commit; when a hook refuses the merge commit, the checkout stays as it was. It does not push.

The checkout of your repository must be on the base branch, without uncommitted or untracked files. An ignored file is no problem unless the merge would overwrite it. When the checkout is not ready, a loop waits with the merge (`waiting:merge`), says what to do in one notification, and goes on by itself once it is ready. Like every wait for a merge, it parks after `loop.merge_wait_max_h`. `ork land` refuses instead (exit `3`).

## What may land

`ork land` lands only an approved attempt, or on Gitea also one whose pull request is already open. Anything else is refused (exit `3`). `ork reconcile` merges an open pull request only while its attempt is approved, and never one of a loop with [`loop.merge_by=person`](#a-person-merges-loopmerge_byperson).

When a later review or acceptance of the loop does not pass, the attempt loses its approval. The pull request stays open, both commands say why, and the next pass approves it again.

[Limits](limits.md#merging) lists the known ways around these rules.
