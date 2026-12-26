# Setup

The [quick start](../README.md#quick-start) gets a first task running. This page has what it leaves out.

## Requirements

**System.** `ork loop` needs Linux with `systemd --user` and user lingering (`loginctl enable-linger "$USER"`). The rest of the `ork` CLI also runs on macOS.

**Sandbox.**

- `bwrap` (bubblewrap), with user namespaces enabled. A round needs a `bwrap` inside a `bwrap`. Ubuntu needs [an AppArmor profile](#ubuntu-the-apparmor-profile-for-bwrap) for that.
- `socat` on `loop.step_path`. The Bash sandbox of `claude` does not start without it.
- GNU `timeout` at `/usr/bin/timeout`.

**Python and git.** Python 3.10 or newer, standard library with `sqlite3` only. git 2.31 or newer, for `git rev-parse --path-format`.

**Agent.** The `claude` CLI on `loop.step_path`, and an OAuth token from `claude setup-token`.

**Forge.** Optional: [`gh`](https://cli.github.com/) for GitHub pull requests. Gitea needs nothing more than Python. With neither, ork merges locally.

**Your repository.**

- At least one commit.
- A test suite that passes and runs at least one test.
- A `.gitignore` for the files that the suite leaves behind, such as `__pycache__/`.

### Ubuntu: the AppArmor profile for bwrap

Ubuntu 23.10 and newer restrict user namespaces with AppArmor. A round runs in a sandbox, and the Bash sandbox of `claude` starts a second `bwrap` inside it. Without a profile that allows this, no round can start. The profile `bwrap-userns-restrict`, which Ubuntu ships, is not enough: it blocks the inner `bwrap`.

When this is the case, `ork setup` shows a text in the `fix` of its row `userns`. Paste it as a whole into a shell. It writes the profile `/etc/apparmor.d/bwrap`, turns `bwrap-userns-restrict` off when that file is there, and loads the new profile. `ork loop runner --check` fails until then. ork never runs `sudo` itself.

**What it loosens:** `bwrap`, and with it every program that starts it, can make user namespaces, which Ubuntu restricts. On Ubuntu 26.04 the image loaders of GNOME also start `bwrap`: they keep that sandbox, but lose the second limit that `bwrap-userns-restrict` put on them.

To take it back, paste this. It removes the profile and turns `bwrap-userns-restrict` on again when that file is there:

```bash
{
sudo apparmor_parser -R /etc/apparmor.d/bwrap
sudo rm /etc/apparmor.d/bwrap
if [ -e /etc/apparmor.d/bwrap-userns-restrict ]; then
  sudo rm -f /etc/apparmor.d/disable/bwrap-userns-restrict
  sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict
fi
}
```

## Install, update, uninstall

`install.sh` checks the requirements of the `ork` CLI, says which programs `ork loop` would miss (`./install.sh --check` does only that), and makes two links into `skills/` of this checkout: `~/.claude/skills/orkestra` and `~/.claude/skills/orkestra-setup`. They are links, not copies, so `git pull` updates ork in place.

Instead of the alias you can put a small wrapper into `~/.local/bin/ork`.

To update while the runner is a service:

1. Stop the runner: `systemctl --user stop ork-loop-runner.service`.
2. Update the code: `git -C ~/.local/share/orkestra-src pull`.
3. When the output of `ork loop runner --units` has changed, [install the units](#run-it-as-a-service) again.
4. Start the runner: `systemctl --user start ork-loop-runner.service`.

In a terminal, end the runner with Ctrl-C and start `ork loop runner` again after the update.

Aliases, wrappers and units that name `scripts/ork.py`, and skill links that lead to the top of the checkout, are from the time before `cli/` and `skills/`. They go on working. `./install.sh` puts new links in the place of such links.

Some versions need more steps. See **Upgrading** under each newer version in the [changelog](../CHANGELOG.md).

Flags of the installer:

- `./install.sh` links into `~/.claude/skills`.
- `./install.sh --all` also links into `~/.agents/skills` and `~/.codex/skills`, when they exist.
- `./install.sh --dir <path>` links into `<path>` and not into `~/.claude/skills`. You can repeat it.
- `./install.sh --uninstall` removes the links that the script made. Pass the same flags as at the install. It leaves the service and the old copies of its units, the token, the database, all work, the versions and the wrapper that `ork install` made and the state of the desktop window, and prints each of them that is there with the command that removes it. Stop the service first when its unit starts ork through `~/.claude/skills`: that link is then gone.

## The ork of a package

A package that brings ork along keeps it in a folder of the system, which the next package update overwrites. `ork install`, run from that ork, copies it into `~/.local/share/orkestra-cli`, one folder per version, so an update never changes the code under a runner that works. `current` there leads to the version in use and `previous` to the one before. When nothing is at `~/.local/bin/ork`, it also puts a small wrapper there that starts `current`.

When a version is there already, `ork install` only repairs its reader of agent sessions, the files in `cli/bin`: when one is missing or not as in the package, it comes from the package again.

To update, run `ork install` from the newer package. When the runner is installed as a service, its units are written anew, and a runner that is on is restarted with the new version. Rounds and steps that run go on with the old one. When the new version does not start, or a unit cannot be written or reloaded, the old units come back, a runner that was on is restarted with them, and the command ends with exit 1. A runner that was off stays off. A runner that you started in a terminal keeps its version until you start it again.

The unit files keep their mode, also when the old ones come back, and a new unit file is readable for you only. The units get their `ORK_` variables, such as `ORK_WORKTREES` or `ORK_BRIEFS`, from your shell. When an installed unit has one that the new units would lose or get with another value, `ork install`, `ork install --back` and `ork service on` change nothing, name the variable and the file, and end with exit 3. Set the variable in the shell to the value in the unit and run the command again. A variable that ork does not write into units belongs in a drop-in (`systemctl --user edit`), not in the unit file.

`ork install --back` changes to the version before, in the same way. A second `--back` returns.

To link the skills of an installed ork, run its `install.sh`: `~/.local/share/orkestra-cli/current/install.sh`. The links lead through `current`, so they follow every later update and `ork install --back`. Its `--uninstall` removes these links, whichever installed version made them.

When the runner service starts another ork, or `ork.db` comes from one, `ork install` is refused. `--anyway` installs beside it and leaves its units alone.

## The token

The token file must be under `~/.config/`; no round starts with a file elsewhere. Give it mode `600`, so that only you can read it.

If `claude` is not in one of the default folders (`~/.local/bin`, `/usr/local/bin`, `/usr/bin`, `/bin`), as with nvm or npm, add its folder:

```bash
ork config-set loop.step_path "$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:/path/to/claude/dir"
```

## The sandbox check

`ork loop runner --check` tests this machine. It looks at:

- lingering, `bwrap`, nested user namespaces and `socat`;
- the length of the temporary path of a round;
- whether a round can reach the token;
- both step sandboxes: `proofs` without network, `setup` with network.

It then runs 10 real rounds with Claude Haiku on a scratch repository, one per role. That takes a couple of minutes and few tokens. While it runs, it writes short-lived `.ork-probe-*` files into your home directory, `~/.claude`, `~/.config`, `~/.config/orkestra`, `/tmp` and ork's own directories.

If a probe fails, the runner starts nothing until a new `--check` passes.

When the `claude` binary changes later, the runner checks again by itself and holds new work until that check passes. Until then it tries again about once an hour. You get one notification when the hold starts and one that names the probes that failed.

When the provider stops every round that failed, the check did not finish, and its text says why: a limit, an outage, or a refused token. A limit or an outage ends without you. A refused token does not: give a new one with `ork token`. You get a notification for it.

## Run it as a service

`ork loop runner` works in a terminal until you stop it. As a service it also starts with the machine and after a crash.

`ork service on` sets that up. It turns lingering on when it is off, runs the sandbox check unless the recorded one passed for your `claude` binary, writes both units, enables the runner and starts it. A unit file that you had changed is kept as `<name>.old`, open to no more users than the file it copies. Modes and `ORK_` variables are treated as `ork install` treats them, see above. `ork service off` stops the runner and disables it. The units, the token and lingering stay, and rounds and steps that run go on to their end.

Own lines for the unit belong into `systemctl --user edit ork-loop-runner.service`. ork never touches the file that this makes.

The manual way still works. `ork loop runner --units` prints two systemd units one after the other, each under a line with its path. This writes them to their files:

```bash
mkdir -p ~/.config/systemd/user
ork loop runner --units | awk '/^# ~\/.config/ {f = ENVIRON["HOME"] substr($2, 2)} f {print > f}'
systemctl --user daemon-reload
systemctl --user enable --now ork-loop-runner.service
```

The unit `ork-notify@.service` holds the value of `notify.cmd` from the moment you printed it. After you change `notify.cmd`, write the units again.

With an `ORK_STATE` of its own, an instance has a tag in the names of its units, such as `ork-1a2b3c-loop-runner.service`, so two instances can run on one machine. Instead of the last two commands above, run the one that `ork loop runner --units | tail -1` prints after `# then:`. If the instance is installed as `ork-loop-runner.service`, from ork 0.7.3 or older, that command also removes the old service, because two runners must not work on one state directory.

Without a service and without a terminal, a timer can run single ticks with `ork loop runner --once`. If it is slower than every 5 minutes, set `loop.tick_s` to its interval in seconds. Otherwise the time between two ticks counts as downtime, and not toward the wait limits.

## Before the first loop of a job

A **job** is one goal in one repository, with one or more tasks. Before its first loop starts, a job

- has `--repo`, `--suite` and `--done-cond`;
- is moved to `next` with `ork plan-move`;
- has passed `ork preflight`. That fetches origin, checks the git identity and the access for landing, and runs the job's setup command and suite on the newest base.

`ork loop start` starts a task at once. `ork loop enqueue` puts it into the queue, where a higher `--prio` goes first:

```bash
ork loop enqueue rate-limit 1 --prio 10 --set budget.loop_usd=10
```

ork tests in fresh worktrees, so folders that git does not track, such as `.venv` or `node_modules`, are missing there. The job's setup command makes them (`ork plan-set <job> --setup '<command>'`). It runs before the suite, and in a loop also before the commands of the contract criteria and of review findings. In a loop without TDD it also runs in the loop's worktree, the one in which the rounds `green`, `review` and `acceptance` work, and runs again there after a commit, such as one that changed a dependency file. A failure there does not stop the loop, and what it writes there beside ignored files is not kept, so put the environment into `.gitignore`. In a loop it has network, while the suite and these commands have none. In a loop, both see only the folders of `loop.step_path` as `PATH`, and your home directory is hidden except for the paths in `loop.step_ro_paths`. The suite of a loop cannot write into the worktree; it can write to `$TMPDIR` and `.pytest_cache`.

### A Python virtual environment

A loop does not see the environment that is active in your shell. Let the setup command make one, and call its programs by their path:

```bash
ork plan-set rate-limit --setup "python3 -m venv .venv && .venv/bin/pip install -q pytest" --suite ".venv/bin/pytest -q"
```

Write `.venv/bin/pytest` in `--accept` too, and `.venv/` into `.gitignore`. `ork preflight` and `ork brief-check` warn when a loop would not find the program that a command starts with. A loop whose checks would need such a program does not start; when the CI runs the suite, that looks at `--accept` only. The CI runs it when `loop.trial_suite=ci` is set, the job lands with GitHub pull requests, `loop.ci.expect` names a check, the task has an `--accept` and `loop.suite_junit_cmd` is unset.

A longer task gets a text file, the **brief**: `ork task-add <job> <n> --brief <file>`. Run `ork brief-check <job> <n>` before you start its loop. [Specs and promises](specs.md#example) shows one.

To run the tests of ork itself, see [CONTRIBUTING.md](../CONTRIBUTING.md).
