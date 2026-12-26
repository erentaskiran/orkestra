# How the numbers were counted

Counted on 2026-12-26 at commit `8b1fecca` (pull request #781, v0.9.0), from git, GitHub and the maintainer's `ork.db`. The database is not public, so you can repeat only what comes from git and GitHub.

| Number | How it was counted |
|---|---|
| 428 merged pull requests | GitHub, all merged pull requests of this repository |
| 345 of them by loops | finished loops whose pull request is one of the 428 |
| 242 between v0.6.0 and v0.9.0, 217 by loops | `git log --first-parent v0.6.0..8b1fecca`, each number compared with the loops |
| 3.6 days for these 242 | from the commit of `v0.6.0` to `8b1fecca` |
| median 43 minutes, $2.35 | all 345 finished loops |
| median 14.6 minutes, $2.07 | the 61 of them that were created on 2026-12-23 |
| median 55 minutes, $7.93 | the 33 of them that were created on 2026-12-25 and 2026-12-26 |
| 72 sent back at least once | a loop that went back to writing from the tests (34), review (24), acceptance (16) or landing (18); some went back for more than one reason |
| 52 stopped at least once | a loop that was parked and finished later |

What to know about them:

- **Time** runs from the start of the first step to the end of the last. It includes waiting for GitHub's checks and stops on the way, but not the time in the queue before the start.
- **Dollars** are the API price that the `claude` CLI reports. A subscription is billed differently.
- **Cancelled loops** are not in the medians. There were 76; 55 of them never got past the start.
- **One repository.** Only 3 finished loops ran on another one. How ork does on your code is not measured here.
- **The tasks were prepared.** Most had a brief that names the files, the limits and the command that proves the result, often written by another agent session. 39 finished loops had only a GitHub issue, and ork wrote their brief.
- **Settings.** The test-first mode was off in all 345 loops. Many of the loops since 2026-12-23 left the full suite to GitHub's checks (`loop.trial_suite=ci`), which makes them faster.
