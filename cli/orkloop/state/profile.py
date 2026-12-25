"""The profile: ork config-set, config-show."""
from . import core, schema
from .config import LOOP_KEYS, check_value, loop_key
from .core import Usage, now


CONFIG_KEYS = {
    "harness": "where orkestra runs: t3, claude-code, codex or other",
    "dispatch": "how to start a background worker in this harness (free text)",
    "model.lookup": "model for lookups (find, list)",
    "model.scout": "model for research and bug mechanisms",
    "model.implement": "model for normal implementation",
    "model.hard": "model for hard implementation (see the hard triggers)",
    "model.plan": "model for planning",
    "model.review": "model for every review",
    "model.design": "model for UI and UX design",
    "model.write": "model for prose (docs, READMEs, release notes) and for reviewing prose",
    "language": "language to talk to the user in",
    "authorized": "default authorizations, comma separated",
    "parallel": "max workers at once, or none for no cap",
    "limit.collapse_lines": "max changed lines of a collapsed attempt (default 40)",
    "limit.fix_lines": "max changed lines of a fix after a review block (default 10)",
    "watchdog.stale_minutes": "minutes without an ork event before a run counts as stalled (default 15)",
    "watchdog.wake": "shell command ork watchdog runs on a stall (gets ORK_WATCHDOG_REASON), e.g. notify-send",
}


def cmd_config_set(a):
    if a.key not in CONFIG_KEYS and loop_key(a.key) is None:
        raise Usage(f"unknown key {a.key}; known: {', '.join([*CONFIG_KEYS, *LOOP_KEYS])}")
    check_value(a.key, a.value)
    with core.locked():
        c = schema.db()
        c.execute("INSERT OR REPLACE INTO config VALUES(?,?,?)", (a.key, a.value, now()))
        core.event(c, None, "config", a.key, a.value)
        c.commit()
    print(f"{a.key} = {a.value}")


def cmd_config_show(a):
    c = schema.db()
    rows = {r["key"]: r["value"] for r in c.execute("SELECT * FROM config")}
    if not rows:
        print("no profile yet: run the orkestra-setup skill, or use the defaults in protocol.md and harnesses.md of skills/orkestra/references")
        return
    for k, why in CONFIG_KEYS.items():
        print(f"{k} = {rows.get(k, '(default)')}    # {why}")


def args_config_set(s):
    x = s.add_parser("config-set", help="set a profile value (orkestra-setup writes these)")
    x.add_argument("key"); x.add_argument("value"); x.set_defaults(f=cmd_config_set)


def args_config_show(s):
    x = s.add_parser("config-show", help="the profile: harness, models per role, language, defaults")
    x.set_defaults(f=cmd_config_show)
