# Interactive skill

Beside `ork loop`, the repository has two optional skills for chat agents. They use the same `ork.db`.

**`/orkestra`** ([SKILL.md](../skills/orkestra/SKILL.md)) turns the agent you chat with into the one that plans and hands out the work.

- It plans jobs with you and starts background workers in separate worktrees. `skills/orkestra/scripts/overlap.sh` checks that they do not touch the same files.
- It insists on `ork verify` and on a review, with at most 2 rounds.
- It has four [modes](../skills/orkestra/references/modes.md): `cowork`, `plan`, `full send` and `night`.
- It was tested from end to end only on T3 Code. For Claude Code, Codex and others see [harnesses](../skills/orkestra/references/harnesses.md). The [protocol](../skills/orkestra/references/protocol.md) has the details.

**`/orkestra-setup`** ([SKILL.md](../skills/orkestra-setup/SKILL.md)) finds your agent program, the models, the access for landing and whether Linux is ready for `ork loop`. It saves your answers with `ork config-set` and changes no skill file.

## Let an agent install it

Paste this into your coding agent:

```text
Install the orkestra skill from https://github.com/erentaskiran/orkestra:
1. Clone it to ~/.local/share/orkestra-src (or run git pull if it is already cloned there).
2. Run ./install.sh --check and show me the output. If a required item is missing, stop and tell me how to install it on this OS.
3. Run ./install.sh (add --all if I also use Codex or ~/.agents/skills).
4. Run python3 -I tools/junit_unittest.py --by class - cli/tests/*/test_*.py (it takes a few minutes) and show me the summary line.
5. Read ~/.local/share/orkestra-src/skills/orkestra-setup/SKILL.md and follow it to configure my models, provider, and optional ork loop setup.
```
