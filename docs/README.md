# orkestra documentation

Start with the [quick start](../README.md#quick-start). These pages hold the details.

| Page | What it answers |
|---|---|
| [Setup](setup.md) | What the machine needs, the runner as a service, updating, uninstalling |
| [How it works](how-it-works.md) | The phases of a loop, the sandbox, tests that gaming cannot pass, memory |
| [Configuration](configuration.md) | Settings, their levels and defaults; paths and environment variables |
| [Operations](operations.md) | Watching and steering loops, what a loop waits for, what needs you |
| [Landing](landing.md) | GitHub pull requests, Gitea, local merges |
| [Specs and promises](specs.md) | Outcomes that must still hold after later merges |
| [CLI](cli.md) | Every command by area, and the exit codes |
| [Desktop window](desktop.md) | Installing, using and removing the app, with all keys |
| [Live agent events](events.md) | The format of what an agent does, and what keeps secrets out of it |
| [Interactive skill](interactive-skill.md) | `/orkestra` and `/orkestra-setup` for chat agents |
| [Limits](limits.md) | Known gaps |
| [Numbers](numbers.md) | How the numbers in the README were counted |
| [Repository layout](repository.md) | Where the code is |

Three words come up everywhere:

- A **loop** is one task on its way to a merge.
- A **round** is one session of an agent in a loop. A **step** is work that ork does itself between rounds, without an agent.
- A loop that is **parked** has stopped and says why. Its work is kept.
