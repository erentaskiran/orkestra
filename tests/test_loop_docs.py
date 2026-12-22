#!/usr/bin/env python3
"""Tests that keep SKILL.md and references/*.md true: every ork command, flag and setting they name in code exists,
and they explain specs, promises and the loop commands.
Run: python3 -I tests/test_loop_docs.py -v"""
import argparse, glob, os, re, sys, unittest
from unittest import mock
sys.dont_write_bytecode = True

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import ork
from orkloop import config, spec

SKILL = "SKILL.md"
PROTOCOL = "references/protocol.md"
MODES = "references/modes.md"
DOCS = [SKILL, *sorted(os.path.relpath(p, ROOT) for p in glob.glob(os.path.join(ROOT, "references", "*.md")))]
FENCE = re.compile(r"^[ \t]*```")
SPAN = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)", re.S)
QUOTED = re.compile(r"""(?<!\w)('[^']*'|"[^"]*")""")
CALL = re.compile(r"(?<![\w.-])(?:ORK|ork\.py|ork)\s+([a-z][a-z-]*)")
SECOND = re.compile(r"\s+([a-z][a-z-]*)")
FLAG = re.compile(r"(?<![\w-])--[a-z][a-z-]*")
SETTING = re.compile(r"(?<![\w./-])(?:loop|memory|budget|admission|notify|watchdog|limit|model)"
                     r"(?:\.(?:[a-z0-9_]+|<[a-z_]+>))+")
GROUPS = ("loop", "spec", "claim", "memory")
PROSE = ("owns", "checks", "command")


def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as f:
        return f.read()


def flat(text):
    return " ".join(text.split())


def split_code(text):
    """The lines of the fenced blocks of `text` and the backtick spans of the rest."""
    lines, rest, fenced = [], [], False
    for line in text.splitlines():
        if FENCE.match(line):
            fenced = not fenced
            rest.append("")
        elif fenced:
            lines.append(line)
        else:
            rest.append(line)
    spans = [m.group(2).strip() for part in re.split(r"\n[ \t]*\n", "\n".join(rest)) for m in SPAN.finditer(part)]
    return lines, spans


def calls(text):
    """(command words, flags) of every ork call in the code of `text`."""
    lines, spans = split_code(text)
    found = []
    for code in lines + spans:
        code = QUOTED.sub(" ", code)
        starts = [m for m in CALL.finditer(code) if m.group(1) not in PROSE]
        for m, end in zip(starts, [x.start() for x in starts[1:]] + [len(code)]):
            words, rest = (m.group(1),), m.end()
            second = SECOND.match(code, rest) if m.group(1) in GROUPS else None
            if second:
                words, rest = (*words, second.group(1)), second.end()
            found.append((words, FLAG.findall(code[rest:end])))
    return found


class Captured(Exception):
    def __init__(self, parser):
        super().__init__("parser built")
        self.parser = parser


def real_parser():
    """The parser ork.main builds; no command runs."""
    def capture(self, *args, **kwargs):
        raise Captured(self)

    with mock.patch.object(argparse.ArgumentParser, "parse_args", capture):
        try:
            ork.main(["plans"])
        except Captured as e:
            return e.parser
    raise AssertionError("ork.main built no parser")


def subcommands(parser):
    return next((a.choices for a in parser._actions if isinstance(a, argparse._SubParsersAction)), {})


def flags_of(parser):
    return {option for action in parser._actions for option in action.option_strings}


def every_flag(parser):
    return flags_of(parser).union(*(every_flag(child) for child in subcommands(parser).values()))


def problems(parser, text):
    """What the code of `text` names that `parser` does not have."""
    out = []
    for words, flags in calls(text):
        leaf, name = parser, " ".join(words)
        for word in words:
            leaf = subcommands(leaf).get(word)
            if leaf is None:
                break
        if leaf is None:
            out.append(f"no command: {name}")
        elif subcommands(leaf):
            out.append(f"no subcommand: {name}")
        else:
            out += [f"no flag of {name}: {flag}" for flag in flags if flag not in flags_of(leaf)]
    known = every_flag(parser)
    out += [f"no ork command has the flag {flag}" for span in split_code(text)[1] if span.startswith("--")
            for flag in FLAG.findall(QUOTED.sub(" ", span)) if flag not in known]
    return out


def settings(text):
    lines, spans = split_code(text)
    return [name for code in lines + spans for name in SETTING.findall(code)]


def section(text, heading, level="##"):
    """The part of `text` from the heading that starts with `heading` to the next heading of its level or above."""
    m = re.search(rf"^{level} {re.escape(heading)}.*?(?=^#{{1,{len(level)}}} |\Z)", text, re.M | re.S)
    return m.group(0) if m else ""


def fenced_blocks(text):
    return [block.splitlines() for block in re.findall(r"^```[^\n]*\n(.*?)^```", text, re.M | re.S)]


class DocsNameRealThings(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.parser = real_parser()

    def test_commands_and_flags_exist(self):
        found = sum(len(calls(read(name))) for name in DOCS)
        self.assertGreater(found, 100)
        self.assertEqual([f"{name}: {p}" for name in DOCS for p in problems(self.parser, read(name))], [])

    def test_settings_exist(self):
        found = [(name, key) for name in DOCS for key in settings(read(name))]
        self.assertGreater(len(found), 5)
        self.assertEqual([(name, key) for name, key in found
                          if key not in ork.CONFIG_KEYS and config.loop_key(key) is None], [])

    def test_the_check_finds_mistakes(self):
        for wrong in ("`ORK spec shw S`", "`ORK spec`", "`ORK nope <job>`", "`ORK loop resume <L-id> --take-suite`",
                      "`ORK task-add j 1\n--cover x`"):
            with self.subTest(wrong=wrong):
                self.assertTrue(problems(self.parser, wrong))
        self.assertEqual(problems(self.parser, "`ORK task-add j 1 --covers 'S-1=x --nope'`"), [])


class DocsCoverSpecsAndLoops(unittest.TestCase):
    def names_call(self, text, *words, flag=None):
        self.assertTrue(any(w == words and (flag is None or flag in f) for w, f in calls(text)),
                        f"no call {' '.join(words)} {flag or ''}")

    def has(self, part, text):
        self.assertTrue(part in flat(text), f"missing: {part}")

    def test_section_8_explains_specs_and_promises(self):
        text = section(read(PROTOCOL), "8. Specs and promises")
        self.assertTrue(text, "no section 8")
        subs = subcommands(subcommands(real_parser())["spec"])
        self.assertTrue(subs)
        for sub in subs:
            self.names_call(text, "spec", sub)
        self.names_call(text, "task-add", flag="--covers")
        code = [flat(span) for span in split_code(text)[1]]
        for word in ("built", "unproven", "stalled", "needs a look", "part", "manual"):
            self.assertIn(word, code)
        for word in ("built", "unproven", "stalled", "needs a look"):
            self.assertIn(word, spec.STATUSES)
        self.has("only the user approves", text)

    def test_full_send_leaves_promises_to_the_user(self):
        modes = read(MODES)
        text = modes[modes.index("\n## full send"):modes.index("\n## night")]
        self.has("only the user approves", text)
        self.has("protocol.md section 8", text)

    def test_skill_leads_to_the_new_sections(self):
        skill = read(SKILL)
        procedure = section(skill, "Procedure")
        self.names_call(procedure, "spec", "gaps")
        self.names_call(procedure, "task-add", flag="--covers")
        self.has("protocol.md section 8", skill)
        tool = section(skill, "The ork tool")
        self.has("exit 65", tool)
        self.has("protocol.md section 9", tool)

    def test_brief_template_has_the_promises_line(self):
        lines = next(b for b in fenced_blocks(read(PROTOCOL)) if b[0].startswith("ROLE: <implement | design>"))
        starts = [line.split(" ")[0] for line in lines]
        self.assertIn("PROMISES", starts)
        at = starts.index("PROMISES")
        self.assertLess(starts.index("SKILL:"), at)
        self.assertLess(at, starts.index("DECISIONS"))
        self.assertEqual(lines[at + 1], "- <ID> <promise text> PROOF: <proof>")

    def test_cards_have_the_promises_line(self):
        protocol = read(PROTOCOL)
        for card in ("6.3", "6.7"):
            with self.subTest(card=card):
                blocks = fenced_blocks(section(protocol, card, "###"))
                self.assertTrue(any(line.startswith("Promises: <repo> | ") for b in blocks for line in b))

    def test_section_9_explains_loops(self):
        text = section(read(PROTOCOL), "9. Loops")
        self.assertTrue(text, "no section 9")
        self.names_call(text, "loop", "enqueue")
        self.names_call(text, "brief-check")
        self.names_call(text, "task-set", flag="--loop")
        self.names_call(text, "loop", "resume", flag="--take-job-suite")
        for part in ("loop.ci.expect", "loop.ci.missing_min", "ci-missing", "65", "ork.db-wal", "ork.db-shm",
                     "backup/", "ork-loop-runner.service"):
            self.has(part, text)

    def test_each_rule_stands_in_one_place(self):
        docs = {name: flat(read(name)) for name in DOCS}
        for rule in ("spec approve", "spec accept", "--take-job-suite", "loop.ci.", "ork.db-wal"):
            with self.subTest(rule=rule):
                self.assertEqual([name for name, text in docs.items() if rule in text], [PROTOCOL])

    def test_models_are_current(self):
        for name in [*DOCS, "orkestra-setup/SKILL.md"]:
            text = read(name)
            for old in ("Opus 5.5", "Sonnet 5.5", "opus-5-5", "sonnet-5-5"):
                with self.subTest(name=name, old=old):
                    self.assertFalse(old in text, f"{name} names {old}")
        table = section(read(PROTOCOL), "2. Models")
        for model in ("claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"):
            self.has(model, table)


if __name__ == "__main__":
    unittest.main()
