# How the numbers were counted

Counted on 2026-12-23 at commit `cd877a6` (pull request #532), from git, GitHub and the maintainer's `ork.db`. The database is not public, so you can repeat only what comes from git and GitHub.

| Number | How it was counted |
|---|---|
| 261 merged pull requests | GitHub, all merged pull requests of this repository |
| 199 of them by loops | finished loops whose pull request is one of the 261 |
| 75 between v0.6.0 and #532, 71 by loops | `git log --first-parent v0.6.0..cd877a6`, each number compared with the loops |
| 16.5 hours for these 75 | from the commit of `v0.6.0` to `cd877a6` |
| median 72 minutes, $2.21 | all 199 finished loops |
| median 14.5 minutes, $2.07 | the 61 of them that were created on 2026-12-23 |
| 30 sent back at least once | a loop that went back to writing from the tests (17), review (7), acceptance (5) or landing (3); two went back for two reasons |
| 38 stopped at least once | a loop that was parked and finished later |

What to know about them:

- **Time** runs from the start of the first step to the end of the last. It includes waiting for GitHub's checks and stops on the way, but not the time in the queue before the start.
- **Dollars** are the API price that the `claude` CLI reports. A subscription is billed differently.
- **Cancelled loops** are not in the medians. There were 66; 55 of them never got past the start.
- **One repository.** Only 3 finished loops ran on another one. How ork does on your code is not measured here.
- **The tasks were prepared.** Most had a brief that names the files, the limits and the command that proves the result, often written by another agent session.
- **Settings.** The test-first mode was off in all 199 loops. Many of the loops of 2026-12-23 left the full suite to GitHub's checks (`loop.trial_suite=ci`), which makes them faster.
